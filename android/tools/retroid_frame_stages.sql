WITH raw AS (
  SELECT layer_name, frame_number, frame_slice.track_id, track.name AS buffer_track,
         frame_slice.name AS event, TO_MONOTONIC(ts + MAX(dur, 0)) AS event_ns
  FROM frame_slice
  JOIN track ON track.id = frame_slice.track_id
  WHERE layer_name LIKE 'SurfaceView[%gt4localx%](BLAST)%'
    AND track.name GLOB 'Buffer: *'
    AND frame_number > 0
    AND frame_slice.name IN ('Queue', 'Post', 'AcquireFenceSignaled', 'Latch', 'PresentFenceSignaled')
), stages AS (
  SELECT layer_name, frame_number, buffer_track,
         MIN(CASE WHEN event = 'Queue' THEN event_ns END) AS queue_ns,
         MIN(CASE WHEN event = 'Post' THEN event_ns END) AS post_ns,
         MIN(CASE WHEN event = 'AcquireFenceSignaled' THEN event_ns END) AS ready_ns,
         MIN(CASE WHEN event = 'Latch' THEN event_ns END) AS latch_ns,
         MIN(CASE WHEN event = 'PresentFenceSignaled' THEN event_ns END) AS present_ns,
         SUM(event = 'AcquireFenceSignaled') AS ready_events,
         SUM(event = 'Latch') AS latch_events,
         SUM(event = 'PresentFenceSignaled') AS present_events
  FROM raw
  GROUP BY layer_name, frame_number, track_id
)
SELECT *, latch_ns - ready_ns AS ready_to_latch_ns, present_ns - latch_ns AS latch_to_present_ns
FROM stages
ORDER BY layer_name, frame_number, buffer_track;
