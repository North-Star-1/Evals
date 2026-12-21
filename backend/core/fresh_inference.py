"""Observe direct model forwards without allowing a KV cache."""

from contextlib import contextmanager
from dataclasses import dataclass


CACHE_POLICY = "bypass_measurements.v1"


class CacheUseError(ValueError):
    """A forward tried to use cached model state."""


@dataclass
class ForwardCounter:
    count: int = 0


@contextmanager
def observe_fresh_forwards(model):
    counter = ForwardCounter()

    def observe(_model, _args, kwargs):
        if kwargs.get("use_cache") is not False or kwargs.get("past_key_values") is not None:
            raise CacheUseError("A verification forward must disable and omit cached state")
        counter.count += 1

    hook = model.register_forward_pre_hook(observe, with_kwargs=True)
    try:
        yield counter
    finally:
        hook.remove()
