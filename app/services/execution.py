from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context
from threading import BoundedSemaphore
from typing import TypeVar

from flask import Flask

T = TypeVar("T")


class AnswerTimeoutError(TimeoutError):
    pass


class AnswerBusyError(RuntimeError):
    pass


class AnswerExecutor:
    """Bound both the wait time and the number of unfinished answer calls."""

    def __init__(self, max_workers: int = 4) -> None:
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="answer")
        self._slots = BoundedSemaphore(max_workers)

    def run(self, callback: Callable[[], T], timeout: float) -> T:
        if not self._slots.acquire(blocking=False):
            raise AnswerBusyError("All answer workers are busy.")
        try:
            # Never carry the request's Flask context or database session into a worker.
            future = self._pool.submit(Context().run, callback)
        except BaseException:
            self._slots.release()
            raise
        # A timed-out call keeps its slot until it actually finishes.
        future.add_done_callback(lambda _: self._slots.release())
        try:
            return future.result(timeout=timeout)
        except TimeoutError as error:
            future.cancel()
            raise AnswerTimeoutError("Answer wait time exceeded.") from error

    def submit(self, callback: Callable[[], object]) -> bool:
        if not self._slots.acquire(blocking=False):
            return False
        try:
            future = self._pool.submit(Context().run, callback)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(lambda _: self._slots.release())
        return True

    def shutdown(self) -> None:
        self._pool.shutdown(wait=False, cancel_futures=True)


def init_answer_executor(app: Flask) -> None:
    app.extensions["answer_executor"] = AnswerExecutor()
