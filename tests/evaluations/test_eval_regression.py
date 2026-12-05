"""
Eval Regression Gate

Runs the golden dataset (evals/dataset.jsonl) against the API under test and
fails if the score regresses vs evals/baseline.json or a budget is exceeded.
"""
import json
from pathlib import Path

import yaml

from evals.compare import evaluate
from evals.run_eval import run

ROOT = Path(__file__).resolve().parents[2]


def test_eval_gate_passes(tmp_path):
    result = run(ROOT / "evals" / "dataset.jsonl", tmp_path / "results.json")
    baselines = json.loads((ROOT / "evals" / "baseline.json").read_text())
    cfg = yaml.safe_load((ROOT / "evals" / "budgets.yaml").read_text())

    failures, _ = evaluate(result, baselines.get(f"{result['provider']}:{result['model']}"), cfg)
    assert failures == [], "\n".join(failures)
