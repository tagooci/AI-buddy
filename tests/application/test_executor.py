from contextvars import ContextVar
from threading import Event

import pytest

from app.services.execution import AnswerBusyError, AnswerExecutor, AnswerTimeoutError


def test_worker_does_not_inherit_request_context():
    request = ContextVar("synthetic_request", default=None)
    token = request.set("active")
    executor = AnswerExecutor(max_workers=1)
    try:
        assert executor.run(request.get, timeout=2) is None
        assert request.get() == "active"
    finally:
        request.reset(token)
        executor.shutdown()


def test_timed_out_execution_holds_slot_until_callback_releases_it():
    executor = AnswerExecutor(max_workers=1)
    release = Event()
    entered = Event()

    def running():
        entered.set()
        assert release.wait(5)

    try:
        with pytest.raises(AnswerTimeoutError):
            executor.run(running, timeout=0.2)
        assert entered.is_set()
        assert executor.submit(lambda: None) is False
        with pytest.raises(AnswerBusyError):
            executor.run(lambda: None, timeout=1)
    finally:
        release.set()
        executor._pool.shutdown(wait=True)
