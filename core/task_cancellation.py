"""Cooperative cancellation scoped to one synchronous CPU task.

The predicate is owned by the caller. No arrays or session data are retained
after leaving the scope, and sibling executor threads have independent state.
"""
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar


class TaskCancelled(Exception):
    """The task's result is no longer wanted; this is not a conversion failure."""


_CURRENT_TASK: ContextVar[Callable[[], bool] | None] = ContextVar("task_is_current", default=None)


def check_task_cancelled() -> None:
    current = _CURRENT_TASK.get()
    if current is not None and not current():
        raise TaskCancelled()


@contextmanager
def task_cancellation_scope(is_current: Callable[[], bool]) -> Iterator[None]:
    token = _CURRENT_TASK.set(is_current)
    try:
        check_task_cancelled()
        yield
    finally:
        _CURRENT_TASK.reset(token)
