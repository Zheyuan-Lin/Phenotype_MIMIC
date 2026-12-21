"""Strategies are `async (task, ctx) -> Outcome`."""

from .agent import agent
from .arbitrate import arbitrate
from .zeroshot import zeroshot

STRATEGIES = {"zeroshot": zeroshot, "agent": agent}


def build(config, opinions=None):
    """`opinions` is for arbitrate only: {"primary": predictions, "reviewer": predictions}."""
    if config.strategy == "arbitrate":
        return arbitrate(opinions, config.seed)
    return STRATEGIES[config.strategy]
