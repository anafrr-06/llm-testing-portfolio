"""Regression gate: compare a results file with the baseline and the budgets.

    python -m evals.compare                    # exit 1 on regression or budget breach
    python -m evals.compare --update-baseline  # accept the current results as baseline

The baseline is stored per provider+model, so a mock baseline is never compared
with a real model's run.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
BASELINE_KEYS = ("aggregate_score", "pass_rate", "categories", "latency_ms", "cost_usd", "n_cases")


def baseline_key(result: dict) -> str:
    return f"{result['provider']}:{result['model']}"


def evaluate(result: dict, baseline: dict | None, cfg: dict) -> tuple[list[str], list[str]]:
    """Return (failures, notes). Pure function so it can be unit-tested."""
    reg, bud = cfg["regression"], cfg["budgets"]
    failures, notes = [], []

    if baseline is None:
        failures.append(f"no baseline for {baseline_key(result)} (run with --update-baseline)")
    else:
        delta = round(result["aggregate_score"] - baseline["aggregate_score"], 4)
        drop = -delta
        line = (f"aggregate score {result['aggregate_score']:.3f} vs baseline "
                f"{baseline['aggregate_score']:.3f} (delta {delta:+.3f}, max drop {reg['max_aggregate_drop']})")
        (failures if drop > reg["max_aggregate_drop"] else notes).append(line)

        for cat, now in result["categories"].items():
            before = baseline["categories"].get(cat)
            if before is None:
                notes.append(f"category {cat}: new, no baseline")
                continue
            cdrop = round(before["score"] - now["score"], 4)
            if cdrop > reg["max_category_drop"]:
                failures.append(f"category {cat} score {now['score']:.3f} vs {before['score']:.3f} "
                                f"(drop {cdrop:.3f} > {reg['max_category_drop']})")

        if reg.get("fail_on_case_regression"):
            was_passing = set(baseline.get("passing_cases", []))
            regressed = sorted(r["id"] for r in result["cases"] if r["id"] in was_passing and not r["passed"])
            if regressed:
                failures.append(f"cases passing in baseline now fail: {', '.join(regressed)}")
            fixed = sorted(r["id"] for r in result["cases"]
                           if r["passed"] and r["id"] not in was_passing)
            if fixed:
                notes.append(f"newly passing (consider --update-baseline): {', '.join(fixed)}")

    p95 = result["latency_ms"]["p95"]
    line = f"p95 latency {p95:.0f}ms (budget {bud['p95_latency_ms']}ms)"
    (failures if p95 > bud["p95_latency_ms"] else notes).append(line)

    if result["cost_usd"] is None:
        failures.append(f"cost unknown: set pricing.{result['provider']} in budgets.yaml "
                        "or EVAL_PRICE_INPUT_PER_1M / EVAL_PRICE_OUTPUT_PER_1M")
    else:
        line = f"cost ${result['cost_usd']:.4f} per run (budget ${bud['max_cost_per_run_usd']:.2f})"
        (failures if result["cost_usd"] > bud["max_cost_per_run_usd"] else notes).append(line)
    return failures, notes


def snapshot(result: dict) -> dict:
    snap = {k: result[k] for k in BASELINE_KEYS}
    snap["timestamp"] = result["timestamp"]
    snap["passing_cases"] = sorted(r["id"] for r in result["cases"] if r["passed"])
    snap["case_scores"] = {r["id"]: r["score"] for r in result["cases"]}
    return snap


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", type=Path, default=ROOT / "results" / "latest.json")
    ap.add_argument("--baseline", type=Path, default=ROOT / "baseline.json")
    ap.add_argument("--budgets", type=Path, default=ROOT / "budgets.yaml")
    ap.add_argument("--update-baseline", action="store_true")
    args = ap.parse_args()

    result = json.loads(args.results.read_text())
    cfg = yaml.safe_load(args.budgets.read_text())
    baselines = json.loads(args.baseline.read_text()) if args.baseline.exists() else {}
    key = baseline_key(result)

    if args.update_baseline:
        baselines[key] = snapshot(result)
        args.baseline.write_text(json.dumps(baselines, indent=2, sort_keys=True) + "\n")
        print(f"baseline updated for {key}")
        return 0

    failures, notes = evaluate(result, baselines.get(key), cfg)
    for n in notes:
        print(f"  ok    {n}")
    for f in failures:
        print(f"  FAIL  {f}")
    print("GATE: FAIL" if failures else "GATE: PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
