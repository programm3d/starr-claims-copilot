"""A worker that takes a job and then hangs, so a test can kill it.

python -m tests.integration.crash_worker <database url> <lease seconds>
"""

import sys
import time

from sqlalchemy import create_engine

from app.jobs.queue import LeasedJob
from app.jobs.runner import Done, Runner, Step


def hang(_job: LeasedJob) -> Done:
    print("started", flush=True)
    time.sleep(600)
    raise AssertionError("unreachable")


if __name__ == "__main__":
    Runner(
        create_engine(sys.argv[1]), {"s": Step(hang)}, lease_seconds=float(sys.argv[2])
    ).run_one()
