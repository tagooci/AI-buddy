from threading import Event
from time import monotonic

import pytest

from agent.execution import ReadExecutor
from agent.schemas import AgentError, Deadline


def test_hung_read_returns_on_deadline_and_keeps_its_slot():
    executor = ReadExecutor(workers=1)
    release = Event()
    entered = Event()

    def blocked():
        entered.set()
        release.wait(3)

    start = monotonic()
    try:
        with pytest.raises(AgentError) as timed_out:
            executor.run(blocked, Deadline.after(.05))
        assert timed_out.value.code == "AGENT_TIMEOUT"
        assert entered.is_set()
        assert monotonic() - start < .5
        with pytest.raises(AgentError) as busy:
            executor.run(lambda: None, Deadline.after(1))
        assert busy.value.code == "AGENT_BUSY"
    finally:
        release.set()
        executor.pool.shutdown(wait=True)


def test_rerank_budget_does_not_consume_whole_answer_deadline():
    executor = ReadExecutor(workers=1)
    release = Event()
    start = monotonic()
    try:
        with pytest.raises(AgentError):
            executor.run(lambda: release.wait(3), Deadline.after(2), maximum=.05)
        assert monotonic() - start < .5
    finally:
        release.set()
        executor.pool.shutdown(wait=True)
