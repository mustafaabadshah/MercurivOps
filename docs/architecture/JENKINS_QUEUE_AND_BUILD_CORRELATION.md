# Jenkins Queue & Build Correlation (M51)

## Queue-to-Build Lifecycle
1. `LiveJenkinsHttpClient.trigger_build` submits `/build` or `/buildWithParameters` and extracts `queue_id` from the `Location` header (`/queue/item/{id}/`).
2. `JenkinsExecutionEngine.inspect_queue` queries `/queue/item/{id}/api/json` to distinguish `waiting`, `blocked`, `buildable`, `assigned`, and `cancelled` — never guessing the latest build number.
3. Once `executable.number` is assigned, `inspect_build` and `inspect_tests` independently verify build result (`SUCCESS`, `FAILURE`, `UNSTABLE`, `ABORTED`) and test counts. `UNSTABLE` or failed tests never map to `SUCCEEDED`.
4. `cancel_queue_or_stop_build` handles the queue-to-build transition race (`409` on `/queue/cancelItem` -> returns `requires_build_abort=True` with `build_number` rather than falsely claiming cancellation).
