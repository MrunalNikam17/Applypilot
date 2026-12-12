"""Fail when the stored evaluation report exceeds the nDCG regression tolerance."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.eval.metrics import ndcg_baseline_gate  # noqa: E402

BASELINE_PATH = REPO_ROOT / "data" / "eval_baseline.json"
REPORT_PATH = REPO_ROOT / "docs" / "eval_results.md"


def report_ndcg(path: Path = REPORT_PATH) -> float:
    report = path.read_text(encoding="utf-8")
    for line in report.splitlines():
        if line.startswith("| Full component score (default weights) |"):
            cell = line.split("|")[2].strip()
            match = re.match(r"([0-9]+(?:\.[0-9]+)?)", cell)
            if match is None:
                raise ValueError("Default-score nDCG is missing from the evaluation report.")
            return float(match.group(1))
    raise ValueError("Default-score row is missing from the evaluation report.")


def main() -> None:
    baseline = json.loads(BASELINE_PATH.read_text(encoding="utf-8"))
    current = report_ndcg()
    expected = float(baseline["ndcg_at_10"])
    tolerance = float(baseline["tolerance"])
    if not ndcg_baseline_gate(current, expected, tolerance):
        raise SystemExit(
            f"nDCG@10 regression: current={current:.3f}, baseline={expected:.3f}, "
            f"allowed_drop={tolerance:.3f}"
        )
    print(
        f"nDCG@10 gate passed: current={current:.3f}, baseline={expected:.3f}, "
        f"tolerance={tolerance:.3f}"
    )


if __name__ == "__main__":
    main()
