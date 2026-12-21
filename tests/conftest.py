"""Shared fixtures: a synthetic controlled area, synthetic cards and a scriptable endpoint."""

import asyncio
import csv
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from evopheno.client import Client, Endpoint                       # noqa: E402
from evopheno.config import RunConfig                              # noqa: E402
from evopheno.core import PHENOTYPES                               # noqa: E402
from evopheno.data import sha256                                   # noqa: E402
from evopheno.skills.definitions import Library, make_card         # noqa: E402


def card(phenotype):
    return make_card(phenotype=phenotype,
                     definition_text=f"Does the patient have {phenotype}?",
                     inclusion=f"Documented {phenotype}.",
                     exclusion="Family history alone.",
                     time_window="Any time before or during this admission.",
                     no_mention="NEG", source="synthetic", revision="t1")


@pytest.fixture
def library():
    return Library([card(p) for p in PHENOTYPES])


def note_for(doc_key):
    return f"HISTORY OF PRESENT ILLNESS:\nMARK-{doc_key} patient seen.\n\nPlan: discharge home.\n"


def write_root(base, docs, *, reference=None, index=()):
    """docs: [(doc_key, patient_key, split)]; reference: {(doc, phenotype): 0 | 1 | None}."""
    for sub in ("controlled", "raw/notes", "sealed", "derived"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    with open(base / "controlled" / "split.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["patient_key", "doc_key", "split"])
        w.writerows((p, d, s) for d, p, s in docs)
    with open(base / "raw" / "MANIFEST.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["doc_key", "sha256"])
        for d, _, _ in docs:
            raw = note_for(d)
            (base / "raw" / "notes" / f"{d}.txt").write_text(raw)
            w.writerow([d, sha256(raw)])
    with open(base / "derived" / "note_index.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=["doc_key", "dup_group", "status"])
        w.writeheader()
        rows = {d: {"doc_key": d, "dup_group": "", "status": "included"} for d, _, _ in docs}
        for row in index:
            rows[row["doc_key"]] = row
        w.writerows(rows.values())
    reference = reference or {}
    with open(base / "sealed" / "reference.csv", "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["doc_key", "phenotype", "reference", "valid"])
        for d, _, _ in docs:
            for p in PHENOTYPES:
                value = reference.get((d, p), 0)
                w.writerow([d, p, "" if value is None else value, int(value is not None)])
    return base


class FakeEndpoint:
    """Scriptable endpoint: `reply(body) -> str | dict`; a dict is returned as the raw reply."""

    def __init__(self, reply=lambda body: '{"label": 0}', *, model="fake-model",
                 delay=0.0, finish="stop", usage=True):
        self.reply, self.model, self.delay = reply, model, delay
        self.finish, self.usage = finish, usage
        self.bodies = []

    async def __call__(self, url, body, timeout):
        self.bodies.append(json.loads(json.dumps(body)))
        if self.delay:
            await asyncio.sleep(self.delay)
        out = self.reply(body)
        if isinstance(out, BaseException):
            raise out
        if isinstance(out, dict):
            return out
        return {"model": self.model,
                "usage": {"prompt_tokens": 10, "completion_tokens": 2} if self.usage else {},
                "choices": [{"message": {"content": out}, "finish_reason": self.finish}]}


async def count_chars(endpoint, body):
    return len(json.dumps(body, ensure_ascii=False)) // 4


def client(fake, *, context=100_000, concurrency=4, count=count_chars, host="localhost"):
    endpoint = Endpoint(alias="oss120", model=fake.model, base_url=f"http://{host}/svc",
                        allowed_hosts=("localhost",), context_tokens=context)
    return Client(endpoint, concurrency=concurrency, transport=fake, count_tokens=count)


def config(**over):
    base = {"run_id": "T", "split": "build", "strategy": "zeroshot",
            "models": {"main": "oss120"}}
    base.update(over)
    return RunConfig.load(base)


def user_payload(body):
    return json.loads(body["messages"][1]["content"])


@pytest.fixture(autouse=True)
def _reopen_sealed(tmp_path):
    """The scorer re-seals sealed/ to 000; reopen it so pytest can clean up."""
    yield
    for path in tmp_path.rglob("sealed"):
        path.chmod(0o700)
