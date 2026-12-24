"""A worker for the core's steps, so a test can kill it while it is sending.

python -m tests.integration.core_worker <database url> <core url>
"""

import sys

from sqlalchemy import create_engine

from app.core_adapter.client import CoreClient
from app.core_adapter.reconcile import core_steps
from app.jobs.runner import Runner
from tests.fake_core import PASSWORD, USERNAME

if __name__ == "__main__":
    engine = create_engine(sys.argv[1])
    client = CoreClient(sys.argv[2], USERNAME, PASSWORD)
    Runner(engine, core_steps(engine, client), lease_seconds=2).run_one()
