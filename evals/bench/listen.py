"""A blind listening pack from a run: random ids, a scoring sheet and a separate key.

From services/backend: uv run python ../../evals/bench/listen.py ../../evals/bench/results/RUN
"""

import csv
import secrets
import shutil
import sys
from pathlib import Path

import config
from run import final_attempts

SHEET = config.ROOT / "evals" / "scoring.csv"


def pack(run: Path) -> Path:
    """Writes listening/audio and scoring.csv for listeners, and listening-key.csv for you."""
    folder, key = run / "listening", run / "calls" / "listening-key.csv"
    if folder.exists():
        raise SystemExit(f"{folder} exists. Delete it to make a new pack.")
    (folder / "audio").mkdir(parents=True)
    records = [r for r in final_attempts(run) if not r["failure"]]
    secrets.SystemRandom().shuffle(records)
    header = next(csv.reader(SHEET.read_text(encoding="utf-8").splitlines()))
    ids = []
    with key.open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(["recording_id", "arm", "scenario", "repeat"])
        for record in records:
            ident = secrets.token_hex(4)
            shutil.copyfile(run / "calls" / record["recording"], folder / "audio" / f"{ident}.wav")
            writer.writerow([ident, record["arm"], record["scenario"], record["repeat"]])
            ids.append(ident)
    with (folder / "scoring.csv").open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(header)
        writer.writerows([[ident] + [""] * (len(header) - 1) for ident in sorted(ids)])
    print(f"{len(ids)} recordings in {folder / 'audio'}; keep {key} to yourself")
    return folder


if __name__ == "__main__":
    config.utf8()
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    pack(Path(sys.argv[1]).resolve())
