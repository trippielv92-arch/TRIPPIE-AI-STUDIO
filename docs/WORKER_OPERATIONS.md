# Background worker operations

Start one long-running supervisor for the selected database:

```bash
python -m studio.worker_service --database data/studio.db --poll-seconds 20
```

Run one bounded cycle with the same process lock:

```bash
python -m studio.worker_service --database data/studio.db --once
```

## Duplicate-process protection

The supervisor acquires a non-blocking operating-system lock beside the
database (`data/studio.db.worker.lock`). A second supervisor or one-shot
worker targeting the same database exits rather than running duplicate jobs.
The lock is released by the operating system when the process exits or crashes;
the lock file itself may remain and does not need manual deletion.

The lock is local to one machine and one database path. It does not coordinate
two different machines sharing a database file over a network filesystem.

## Failure recovery

A worker exception is recorded in the `worker_checkpoints` table and activity
log. A failure in a supervisor cycle is logged and checkpointed; the supervisor
waits for its normal poll interval and then attempts another cycle instead of
exiting. SIGINT and SIGTERM request a graceful stop after the current worker
returns.

This does not guarantee recovery from power loss, corrupted storage, an
unavailable network, provider-side outages or a permanently invalid job.
Those cases remain visible as errors and may require owner intervention.

## Restart after reboot

The supervisor is a foreground process. It resumes work when restarted, but
it is not automatically installed as a Linux systemd service or Windows
scheduled task. Configure OS-level startup only after provider selection,
billing limits and autonomous mode have been reviewed.
