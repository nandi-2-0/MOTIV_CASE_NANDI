"""Metadata collected only while the optional chat trace is active."""

from contextlib import contextmanager
from contextvars import ContextVar


_steps = ContextVar("chat_trace_steps", default=None)


@contextmanager
def collect_steps(steps):
    token = _steps.set(steps)
    try:
        yield
    finally:
        _steps.reset(token)


def record(stage, **metadata):
    """Callers pass fixed labels, booleans, counts and public KB IDs only."""
    steps = _steps.get()
    if steps is not None:
        steps.append({"stage": stage, **metadata})
