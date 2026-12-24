from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar, Token

_CTX_BATCH: ContextVar[int | None] = ContextVar("_CTX_BATCH", default=None)


def set_batch(batch_id: int | None) -> Token:
    return _CTX_BATCH.set(batch_id)


def get_batch() -> int | None:
    return _CTX_BATCH.get()


def reset_batch(token: Token) -> None:
    _CTX_BATCH.reset(token)


@contextmanager
def batch_ctx(batch_id: int | None) -> Generator[None, None, None]:
    token = set_batch(batch_id)
    try:
        yield
    finally:
        reset_batch(token)


type AreaChoicesStore = dict[tuple[int, int], list[dict[str, str]]]

_CTX_AREA_CHOICES: ContextVar[AreaChoicesStore | None] = ContextVar("_CTX_AREA_CHOICES", default=None)


def get_area_choices_store() -> AreaChoicesStore | None:
    """Return the admin area choices shared by the active validation run, if any."""
    return _CTX_AREA_CHOICES.get()


@contextmanager
def area_choices_ctx(*, reuse: bool = False) -> Generator[None, None, None]:
    """Share admin area choices within one validation run.

    Choices are loaded once per (office, level) and dropped when the run ends,
    so validation never uses areas from before the latest sync.
    With ``reuse=True`` an already active run is kept (nested calls share it).
    """
    if reuse and _CTX_AREA_CHOICES.get() is not None:
        yield
        return
    token = _CTX_AREA_CHOICES.set({})
    try:
        yield
    finally:
        _CTX_AREA_CHOICES.reset(token)
