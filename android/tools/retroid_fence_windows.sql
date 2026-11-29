-- Replace START_NS and END_NS with monotonic actual-present limits.
CREATE PERFETTO TABLE windows AS
WITH handoffs AS (
  SELECT present.id, tr.utid, present.track_id,
         present.ts AS present_start, present.ts + present.dur AS present_end,
         queue.ts AS queue_start, notice.ts AS handoff
  FROM slice AS present
  JOIN thread_track AS tr ON tr.id = present.track_id
  JOIN slice AS queue ON queue.parent_id = present.id
  JOIN slice AS inner_queue ON inner_queue.parent_id = queue.id
  JOIN slice AS notice ON notice.parent_id = inner_queue.id
  WHERE present.name = 'QueuePresentKHR'
    AND queue.name = 'queueBuffer' AND inner_queue.name = 'queueBuffer'
    AND notice.name GLOB 'onFrameAvailable - SurfaceView*gt4localx*'
    AND present.dur > 0 AND queue.dur > 0
    AND TO_MONOTONIC(notice.ts) BETWEEN START_NS AND END_NS
), pairs AS (
  SELECT *, LAG(handoff) OVER ordered AS previous_handoff,
         LAG(present_end) OVER ordered AS previous_end
  FROM handoffs WINDOW ordered AS (PARTITION BY track_id ORDER BY handoff)
), phases AS (
  SELECT id AS frame, utid, handoff-previous_handoff AS gap_ns,
         'present-before-enqueue' AS phase, present_start AS ts, queue_start-present_start AS dur
  FROM pairs WHERE previous_handoff IS NOT NULL
  UNION ALL
  SELECT pairs.id, utid, handoff-previous_handoff,
         'acquire', call.ts, call.dur
  FROM pairs JOIN slice AS call ON call.track_id = pairs.track_id
  WHERE call.name = 'AcquireNextImageKHR' AND call.ts >= previous_end
    AND call.ts + call.dur <= present_start
  UNION ALL
  SELECT id, utid, handoff-previous_handoff,
         'previous-notify-to-return', previous_handoff, previous_end-previous_handoff
  FROM pairs WHERE previous_handoff IS NOT NULL
)
SELECT * FROM phases WHERE dur > 0;

CREATE PERFETTO VIEW target_states AS
SELECT ts, dur, utid, state, blocked_function, waker_utid
FROM thread_state WHERE dur > 0 AND utid IN (SELECT utid FROM windows);
CREATE VIRTUAL TABLE window_states
USING SPAN_JOIN(windows PARTITIONED utid, target_states PARTITIONED utid);
SELECT phase, IIF(gap_ns>20000000,'long','regular') AS cohort, state,
       COALESCE(blocked_function,'[unknown]') AS function, COUNT(*) AS spans,
       ROUND(SUM(dur)/1e6,3) AS total_ms
FROM window_states GROUP BY 1,2,3,4 ORDER BY phase,cohort,total_ms DESC;
-- This also detects whether the newly requested tracepoints reached Trace Processor.
SELECT name, COUNT(*) AS events
FROM ftrace_event
WHERE name GLOB 'dma_fence*' OR name='sched_blocked_reason'
GROUP BY name;
SELECT f.name, a.key, COUNT(*) AS events
FROM ftrace_event AS f JOIN args AS a USING(arg_set_id)
WHERE f.name IN ('dma_fence_wait_start','dma_fence_wait_end','dma_fence_signaled')
GROUP BY f.name,a.key ORDER BY 1,2;

-- The waking thread is stored on the subsequent runnable state, not on the sleep.
CREATE PERFETTO VIEW target_sleep AS
WITH states AS (
  SELECT ts, dur, utid, state, blocked_function,
         LEAD(ts) OVER states_for_thread AS next_ts,
         LEAD(waker_utid) OVER states_for_thread AS next_waker_utid,
         LEAD(irq_context) OVER states_for_thread AS next_irq,
         LEAD(waker_id) OVER states_for_thread AS next_waker_state
  FROM thread_state WHERE utid IN (SELECT utid FROM windows)
  WINDOW states_for_thread AS (PARTITION BY utid ORDER BY ts, id)
)
SELECT ts, dur, utid, state, blocked_function,
       IIF(next_ts=ts+dur,next_waker_utid,NULL) AS signaler_utid,
       IIF(next_ts=ts+dur,next_irq,NULL) AS in_interrupt,
       IIF(next_ts=ts+dur,next_waker_state,NULL) AS signaler_state_id
FROM states WHERE dur>0 AND state IN ('S','D','DK','D|K');

CREATE VIRTUAL TABLE window_sleep
USING SPAN_JOIN(windows PARTITIONED utid, target_sleep PARTITIONED utid);
WITH groups AS (
  SELECT phase, IIF(gap_ns>20000000,'long','regular') AS cohort,
         COALESCE(thread.name,'[unknown]') AS waker,
         COALESCE(process.name,'[unknown]') AS waker_process, in_interrupt,
         COUNT(*) AS spans, ROUND(SUM(dur)/1e6,3) AS total_ms
  FROM window_sleep
  LEFT JOIN thread ON thread.utid=window_sleep.signaler_utid
  LEFT JOIN process USING(upid)
  GROUP BY 1,2,3,4,5
), top_groups AS (
  SELECT *, ROW_NUMBER() OVER(PARTITION BY phase,cohort ORDER BY total_ms DESC) AS rank
  FROM groups
)
SELECT * FROM top_groups WHERE rank<=8 ORDER BY phase,cohort,rank;

CREATE PERFETTO TABLE waker_predecessors AS
WITH ordered AS (
  SELECT id, ts,
         LAG(ts+dur) OVER states_for_waker AS previous_end,
         LAG(state) OVER states_for_waker AS previous_state,
         LAG(waker_utid) OVER states_for_waker AS earlier_waker,
         LAG(irq_context) OVER states_for_waker AS earlier_irq
  FROM thread_state WHERE utid IN (SELECT DISTINCT signaler_utid FROM window_sleep)
  WINDOW states_for_waker AS (PARTITION BY utid ORDER BY ts,id)
)
SELECT id, earlier_waker, earlier_irq FROM ordered
WHERE ts=previous_end AND previous_state IN ('R','R+');

-- Describes the wake beginning the work interval containing the direct waker.
-- It does not prove that the earlier wake caused this graphics wait.
SELECT sleeping.phase, COALESCE(direct.name,'[unknown]') AS direct_waker,
       COALESCE(earlier.name,'[unknown]') AS earlier_waker, prior.earlier_irq,
       COUNT(*) AS spans, ROUND(SUM(sleeping.dur)/1e6,3) AS total_ms
FROM window_sleep AS sleeping
LEFT JOIN thread AS direct ON direct.utid=sleeping.signaler_utid
LEFT JOIN waker_predecessors AS prior ON prior.id=sleeping.signaler_state_id
LEFT JOIN thread AS earlier ON earlier.utid=prior.earlier_waker
WHERE sleeping.gap_ns>20000000
GROUP BY 1,2,3,4 ORDER BY total_ms DESC LIMIT 25;
CREATE PERFETTO VIEW mali_windows AS
SELECT sleep.ts, sleep.dur, sleep.signaler_utid AS worker_utid,
       IIF(gap_ns>20000000,'long','regular') AS cohort
FROM window_sleep AS sleep
JOIN thread ON thread.utid=sleep.signaler_utid
WHERE phase='present-before-enqueue' AND thread.name GLOB 'mali-cmar-backe*';
CREATE PERFETTO VIEW worker_states AS
WITH ordered AS (
  SELECT ts,dur,utid AS worker_utid,state,blocked_function,
         LEAD(ts) OVER chain AS next_ts,
         LEAD(waker_utid) OVER chain AS next_waker
  FROM thread_state WHERE utid IN (SELECT worker_utid FROM mali_windows)
  WINDOW chain AS (PARTITION BY utid ORDER BY ts,id)
)
SELECT ts,dur,worker_utid,state,blocked_function,
       IIF(next_ts=ts+dur,next_waker,NULL) AS worker_waker
FROM ordered WHERE dur>0;
CREATE VIRTUAL TABLE mali_context
USING SPAN_JOIN(mali_windows PARTITIONED worker_utid, worker_states PARTITIONED worker_utid);
SELECT cohort,state,COALESCE(blocked_function,'[unknown]') AS function,
       COALESCE(thread.name,'[unknown]') AS worker_waker_name,
       COUNT(*) AS spans, ROUND(SUM(dur)/1e6,3) AS total_ms
FROM mali_context
LEFT JOIN thread ON thread.utid=mali_context.worker_waker
GROUP BY 1,2,3,4 ORDER BY cohort,total_ms DESC LIMIT 32;
