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

## Third review

A later review of these fixes, before merging, found more of the same kind:

- **Results could still change.** A worker that lost Redis for 75 seconds was
  taken for dead, and its job ran twice at once. RQ let the later attempt
  overwrite the earlier one, so an indexed upload could end as `failed`. The
  first attempt to end now stores the result with one atomic write, and the
  status is read from there.
- **One broken entry stopped all recovery**, on every worker, in our check and in
  RQ's cleanup and scheduler. Such entries are now dropped one by one.
- **12 of 446 idle stops took 60 seconds**, because of the thread on which RQ
  listens for remote commands. We never use it, so it no longer starts. After the
  fix, 120 of 120 idle stops took about a second.
- **A worker container ignored SIGTERM until it had reached Redis once.** It now
  installs its own handler first.
- **The first version of that handler could hang a worker.** RQ asks its scheduler
  process to stop once and then waits without limit, and a process that has just
  been forked can miss the signal. The worker now repeats the request.
- **Eight protections had no test that failed without them.** Each now has one.

## Guard

`tests/jobs/test_redis_queue.py` puts jobs into each lost state and stops Redis
through a proxy. `scripts/crash_test.py` also kills child processes, and fails
on leftover files or too few kills. CI runs both.

## Lessons

A queue library's "at least once" holds only between its own writes. Keep a
separate record of what was accepted, and compare it with what is queued. A
fault test must prove that its faults happened. If a job can run twice, decide
its result in one atomic write, not by checking first and writing later.
