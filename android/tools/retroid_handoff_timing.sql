-- Substitute the first and last actual-present timestamps (monotonic ns).
-- End enqueue at the consumer notification, before the previous fence can delay queueBuffer's return.
WITH posts AS (
  SELECT present.id, present.track_id, present.ts AS present_start,
         present.ts + present.dur AS present_end, queue.ts AS queue_start,
         notice.ts AS handoff
  FROM slice AS present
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
         LAG(present_end) OVER ordered AS previous_end,
         LAG(id) OVER ordered AS previous_id
  FROM posts WINDOW ordered AS (PARTITION BY track_id ORDER BY handoff)
), phases AS (
  SELECT handoff - previous_handoff AS gap, previous_end - previous_handoff AS tail,
         present_start - previous_end AS between_calls,
         queue_start - present_start AS before_enqueue, handoff - queue_start AS enqueue,
         COALESCE((
           SELECT SUM(wait.dur)
           FROM slice AS wait JOIN slice AS inner_queue ON wait.parent_id = inner_queue.id
           JOIN slice AS queue ON inner_queue.parent_id = queue.id
           WHERE queue.parent_id = pair.previous_id AND wait.name = 'waitForever'
             AND wait.ts >= pair.previous_handoff AND wait.dur > 0
         ), 0) AS previous_fence_wait,
         COALESCE((
           SELECT SUM(call.dur) FROM slice AS call
           WHERE call.track_id = pair.track_id AND call.name = 'AcquireNextImageKHR'
             AND call.ts >= pair.previous_end AND call.ts + call.dur <= pair.present_start AND call.dur > 0
         ), 0) AS acquire,
         COALESCE((
           SELECT SUM(call.dur) FROM slice AS call
           WHERE call.track_id = pair.track_id AND call.name = 'QueueSubmit'
             AND call.ts >= pair.previous_end AND call.ts + call.dur <= pair.present_start AND call.dur > 0
         ), 0) AS submit
  FROM pairs AS pair WHERE previous_handoff IS NOT NULL
)
SELECT CASE WHEN gap > 20000000 THEN 'long' ELSE 'regular' END AS cohort, COUNT(*) AS gaps,
       ROUND(AVG(gap) / 1e6, 3) AS gap_ms,
       ROUND(AVG(previous_fence_wait) / 1e6, 3) AS previous_fence_wait_ms,
       ROUND(AVG(tail - previous_fence_wait) / 1e6, 3) AS other_previous_tail_ms,
       ROUND(AVG(acquire) / 1e6, 3) AS acquire_ms,
       ROUND(AVG(submit) / 1e6, 3) AS submit_ms,
       ROUND(AVG(between_calls - acquire - submit) / 1e6, 3) AS other_between_calls_ms,
       ROUND(AVG(before_enqueue) / 1e6, 3) AS present_before_enqueue_ms,
       ROUND(AVG(enqueue) / 1e6, 3) AS enqueue_to_notification_ms
FROM phases GROUP BY cohort;
