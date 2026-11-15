"""Bound waits for read-only work, retaining capacity until abandoned work really ends."""

from concurrent.futures import ThreadPoolExecutor, TimeoutError
from contextvars import Context
from threading import BoundedSemaphore

from agent.schemas import AgentError

# Leave room for checkpoint persistence and delivery inside the 120 second product budget.
MAX_ANSWER_SECONDS = 110.0


class ReadExecutor:
    def __init__(self, workers=8):
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="agent-read")
        self.slots = BoundedSemaphore(workers)

    def submit(self, callback):
        if not self.slots.acquire(blocking=False):
            raise AgentError("AGENT_BUSY", "Источники временно заняты. Повторите запрос.",
                             retryable=True)
        try:
            future = self.pool.submit(Context().run, callback)
        except BaseException:
            self.slots.release()
            raise
        future.add_done_callback(lambda _: self.slots.release())
        return future

    def run(self, callback, deadline, maximum=None):
        timeout = deadline.remaining(maximum)
        future = self.submit(callback)
        try:
            return future.result(timeout=timeout)
        except TimeoutError as error:
            future.cancel()
            raise AgentError("AGENT_TIMEOUT", "Источник не ответил вовремя.",
                             retryable=True) from error


reads = ReadExecutor()
