"""Background ingestion: accept an upload now, index it later.

`base` holds the job records and the queue port, `runner` executes one job,
and each other module is a queue. Every queue calls the same runner.
"""
