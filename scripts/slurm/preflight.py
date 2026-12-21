"""Pre-submission gate: refuse to start if any check fails.

    python3 scripts/slurm/preflight.py --config runs/z-oss120.json
"""

import argparse
import csv
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from evopheno import DataError, data                           # noqa: E402
from evopheno.config import RunConfig                          # noqa: E402
from evopheno.core import PHENOTYPES                           # noqa: E402
from evopheno.skills import criteria                           # noqa: E402
from evopheno.skills.definitions import load_library           # noqa: E402

CHECKS = []


def check(name):
    def wrap(fn):
        CHECKS.append((name, fn))
        return fn
    return wrap


@check("configuration is valid")
def _config(args, config):
    return f"{config.run_id} split={config.split} strategy={config.strategy} " \
           f"models={config.models} digest={config.digest()}"


@check("cards complete and digests consistent")
def _cards(args, config):
    library = load_library(args.cards)
    library.covers(PHENOTYPES)
    return f"{len(PHENOTYPES)} cards, digest={library.digest()}"


@check("criteria are whole card fields")
def _criteria(args, config):
    if not config.criteria:
        return "S10 not opened"
    blob = json.loads((pathlib.Path(os.environ.get("E01_DATA_ROOT", ".")) /
                       config.criteria).read_text())
    loaded = criteria.load(blob, load_library(args.cards))
    return f"digest={loaded['digest'][:16]}"


@check("endpoint passed T0")
def _capabilities(args, config):
    path = pathlib.Path(args.capabilities)
    if not path.is_file():
        raise DataError(f"{path} not found; run t0.py first")
    rows = {r["alias"]: r for r in csv.DictReader(open(path))}
    out = []
    for alias in sorted(set(config.models.values())):
        row = rows.get(alias)
        if row is None or row["status"] != "VERIFIED":
            raise DataError(f"{alias} did not pass T0 ({row and row['status']})")
        want = os.environ.get(f"EVO_{alias.upper()}_MODEL", "")
        if row["model"] != want:
            raise DataError(f"{alias}: T0 model {row['model']!r} differs from the configured {want!r}")
        out.append(f"{alias}:{row['context_tokens']}")
    return " ".join(out)


@check("reference sealed from prediction")
def _sealed(args, config):
    data.check_sealed(data.root())
    return "sealed/ is not readable"


@check("controlled corpus complete")
def _corpus(args, config):
    base = data.root()
    docs = data.roster(base, config.split)
    data.note_hashes(base, [d for d, _ in docs])
    missing = [d for d, _ in docs if not (base / "raw" / "notes" / f"{d}.txt").is_file()]
    if missing:
        raise DataError(f"{len(missing)} note files are missing")
    return f"{config.split}: {len(docs)} notes, partition check passed"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True)
    ap.add_argument("--cards", default=None, help="default: the config's cards, under the data root")
    ap.add_argument("--capabilities", default="preflight/capabilities.csv")
    args = ap.parse_args()

    failures = 0
    try:
        config = RunConfig.load(json.loads(pathlib.Path(args.config).read_text()))
    except DataError as err:
        print(f"  [blocked] configuration is valid: {err}")
        return 1
    if args.cards is None:
        args.cards = str(pathlib.Path(os.environ.get("E01_DATA_ROOT", ".")) / config.cards)
    for name, fn in CHECKS:
        try:
            print(f"  [ok] {name}: {fn(args, config)}")
        except (DataError, OSError) as err:
            failures += 1
            print(f"  [blocked] {name}: {err}")
    print(f"\n{len(CHECKS) - failures}/{len(CHECKS)} checks passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
