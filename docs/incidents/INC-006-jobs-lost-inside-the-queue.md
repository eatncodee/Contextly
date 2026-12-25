# INC-006: The queue library could lose an accepted upload

- **Date:** 2026-12-25
- **Severity:** S1 (data loss), found before release
- **Detected by:** independent review of the Redis worker, by killing processes
  and stopping Redis between RQ's writes

## Impact

None in use, because the code had not been merged. The upload answered 202, and
its job then stayed `retrying` for good with nothing queued. Our own crash test
had passed twice.

Review found related faults:

- A job name written into Redis ran any Python function in a worker. Our docs
  said JSON payloads prevented that.
- A job that had already failed could be run again and change its result.
- A Redis outage ended every busy worker, and uploads of lost jobs stayed on
  disk.

## Root cause

RQ marks a job as scheduled in one write and schedules it in a later one. If the
process or Redis stops in between, no list holds the job, and RQ's recovery
skips it because it is not marked as started.

The crash test only killed whole workers, so it never hit this gap. It also
passed when it killed nothing and when files were left behind.

## Fix

- Every accepted job is added to an open-jobs set in the same transaction that
  queues it. Idle workers compare that set with RQ's lists, and restart or fail
  any unfinished job that has been in none of them for 15 seconds.
- The same pass deletes uploads whose job is over, and replaces the RQ cleanup
  that restarted finished jobs.
- Workers run the ingest function only and work out the file path themselves.
- A worker claims a lost job before restarting it, and skips a job that already
  ended. The first version did neither, so several idle workers restarted one
  job two or three times. A second review caught this.
- The upload is deleted only after the result is stored. Deleting it first hid the
  real error when the process died in between.
- Workers reconnect after an outage, and stop when asked during one.

## Guard

`tests/jobs/test_redis_queue.py` puts jobs into each lost state and stops Redis
through a proxy. `scripts/crash_test.py` also kills child processes, and fails
on leftover files or too few kills. CI runs both.

## Lessons

A queue library's "at least once" holds only between its own writes. Keep a
separate record of what was accepted, and compare it with what is queued. A
fault test must prove that its faults happened.
