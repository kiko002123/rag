"""Per-request diagnostic codes for generation. Never record input, error messages or arbitrary field names."""
from contextlib import contextmanager
from contextvars import ContextVar
import logging

from pydantic import ValidationError

from src.kb.domain import ProviderUnavailable


class InvalidGeneration(ProviderUnavailable):
    """A model responded, but its content could not be decoded."""


logger = logging.getLogger(__name__)
_events = ContextVar("answer_validation", default=None)
_FIELDS = {"status", "message", "missing_information", "checks", "action", "source_ids"}


@contextmanager
def trace_answer():
    token = _events.set([])
    try:
        yield
    finally:
        _events.reset(token)


def current_events():
    return _events.get()


def record(field: str, reason: str):
    """Only call with application constants or Pydantic's built-in error codes."""
    events = current_events()
    event = {"field": field, "reason": reason}
    if events is not None and len(events) < 20 and event not in events:
        events.append(event)
    logger.info("answer_validation field=%s reason=%s", field, reason)


def record_schema(error: ValidationError):
    for detail in error.errors(include_input=False, include_context=False, include_url=False)[:10]:
        # Extra fields are untrusted model output and may contain source text.
        names = [part for part in detail["loc"] if part in _FIELDS]
        field = ".".join(names) or "answer"
        record(field, detail["type"])
