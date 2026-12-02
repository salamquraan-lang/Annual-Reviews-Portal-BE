"""Helpers shared by the tests that run requests at the same moment."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient

from app.main import create_app


def run_together(calls):
    """Run the calls at the same moment, each with its own client. Returns the responses in order."""
    barrier = Barrier(len(calls))

    def worker(call):
        with TestClient(create_app()) as client:
            barrier.wait()
            return call(client)

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        return list(pool.map(worker, calls))
