-- Substitute the first and last actual-present timestamps (monotonic ns).
SELECT TO_MONOTONIC(present.ts) AS present_start_ns,
       TO_MONOTONIC(queue.ts) AS enqueue_ns,
       TO_MONOTONIC(notice.ts) AS handoff_ns
FROM slice AS present
JOIN slice AS queue ON queue.parent_id = present.id AND queue.name = 'queueBuffer'
JOIN slice AS inner_queue ON inner_queue.parent_id = queue.id AND inner_queue.name = 'queueBuffer'
JOIN slice AS notice ON notice.parent_id = inner_queue.id
WHERE present.name = 'QueuePresentKHR' AND present.dur > 0
  AND notice.name GLOB 'onFrameAvailable - SurfaceView*gt4localx*'
  AND TO_MONOTONIC(notice.ts) BETWEEN START_NS AND END_NS
ORDER BY present_start_ns;
