"""Run configuration; frozen once written to a run directory (a resume needs the same digest)."""

import dataclasses
import hashlib
import json

from .core import SPLITS, fail

STRATEGIES = ("zeroshot", "agent", "arbitrate")

DEFAULT_BUDGET = {"model_requests": 1, "tool_steps": 0,
                  "input_tokens": 200_000, "output_tokens": 4_096}


@dataclasses.dataclass(frozen=True)
class RunConfig:
    run_id: str
    split: str
    strategy: str
    # role -> endpoint alias; "main" is required
    models: dict
    parent_id: str = None
    # who made the change: human or optimizer
    source: str = "human"
    # the one intended change relative to parent_id
    change: str = ""
    decoding: dict = dataclasses.field(
        default_factory=lambda: {"temperature": 0.0, "max_tokens": 256})
    budget: dict = dataclasses.field(default_factory=lambda: dict(DEFAULT_BUDGET))
    # in-flight request cap per endpoint
    concurrency: int = 8
    # subset of skills.tools.TOOLS open to the agent
    skills: tuple = ()
    # strategy text appended after the role template; what an optimizer edits
    prompt_block: str = ""
    seed: int = None
    # Test runs only once every configuration is frozen
    frozen: bool = False
    cards: str = "controlled/frozen_cards.json"
    criteria: str = None
    # arbitrate only: {"primary": run dir, "reviewer": run dir}; predictions, never the reference
    opinions: dict = None

    def __post_init__(self):
        if not self.run_id or "/" in self.run_id:
            fail(f"invalid run_id: {self.run_id!r}")
        if self.split not in SPLITS:
            fail(f"invalid split: {self.split!r}")
        if self.split == "test" and not self.frozen:
            fail("Test runs only after freezing: set frozen=true")
        if self.strategy not in STRATEGIES:
            fail(f"invalid strategy {self.strategy!r}; choose from {STRATEGIES}")
        if "main" not in self.models:
            fail("models must name a main role")
        unknown = set(self.budget) - set(DEFAULT_BUDGET)
        if unknown:
            fail(f"unknown budget fields {sorted(unknown)}")
        if self.strategy in ("zeroshot", "arbitrate"):
            if self.skills:
                fail(f"{self.strategy} uses no tools")
            if self.budget["model_requests"] != 1:
                fail(f"{self.strategy} sends at most one request: model_requests must be 1")
        if self.strategy == "arbitrate":
            if not self.opinions or set(self.opinions) != {"primary", "reviewer"}:
                fail("arbitrate needs opinions = {primary: run dir, reviewer: run dir}")
        elif self.opinions:
            fail("only arbitrate takes opinions")
        if "verify_criteria" in self.skills and not self.criteria:
            fail("verify_criteria needs a criteria file")

    @classmethod
    def load(cls, blob):
        blob = dict(blob)
        blob["skills"] = tuple(blob.get("skills", ()))
        blob["budget"] = {**DEFAULT_BUDGET, **blob.get("budget", {})}
        return cls(**blob)

    def record(self):
        out = dataclasses.asdict(self)
        out["skills"] = list(self.skills)
        return out

    def digest(self):
        blob = json.dumps(self.record(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()[:16]
