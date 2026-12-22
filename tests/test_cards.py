"""The committed definition cards are the ones the runs used, and rebuild from their source."""

import json
import pathlib
import subprocess
import sys

from evopheno.skills import criteria
from evopheno.skills.definitions import load_library

CARDS = pathlib.Path(__file__).resolve().parents[1] / "cards"

# library digests as recorded in each run's run.json
DIGESTS = {"frozen_cards_2026-12-19.json": "2ae08e6fe563d91f",   # existing Z runs
           "frozen_cards_2026-12-20.json": "1fedbf5e302a2f14"}   # B0, B1 and every -c2 config


def test_committed_cards_match_the_recorded_digests():
    for name, digest in DIGESTS.items():
        assert load_library(CARDS / name).digest() == digest, name


def test_committed_criteria_match_the_current_cards():
    library = load_library(CARDS / "frozen_cards_2026-12-20.json")
    blob = json.loads((CARDS / "criteria_2026-12-20.json").read_text())
    assert criteria.load(blob, library)["digest"].startswith("592d1f514ec47b13")
    assert blob == criteria.derive(library)


def test_current_cards_rebuild_from_the_source(tmp_path):
    root = CARDS.parent
    subprocess.run([sys.executable, str(root / "scripts" / "build_cards.py"),
                    str(CARDS / "MIPA_Definition_Cards_EN.md"), str(tmp_path / "c.json")],
                   check=True, capture_output=True)
    assert load_library(tmp_path / "c.json").digest() == DIGESTS["frozen_cards_2026-12-20.json"]
