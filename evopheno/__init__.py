"""EvoPheno v3: one discharge summary x one phenotype -> {"label": 0|1} or FAIL.

    core        phenotypes, final states, strict label parsing
    data        controlled-area access; the reference is for the scorer only
    config      RunConfig (recorded in run.json)
    client      llama.cpp endpoint client; no retries
    task        task input, budget, the logged call interface
    strategies  zeroshot, agent, arbitrate
    skills      note coordinates, definition cards, S8-S10
    runner      async dispatch, single writer, resume
    scoring     independent scorer; depends only on core
"""

from .core import FINAL_STATES, PHENOTYPES, ConfigBlocked, DataError

__all__ = ["PHENOTYPES", "FINAL_STATES", "DataError", "ConfigBlocked"]
