"""Run the golden dataset against a provider and write a results file.

    python -m evals.run_eval                     # mock API on :3100
    EVAL_PROVIDER=anthropic EVAL_MODEL=... python -m evals.run_eval
"""
from __future__ import annotations

import argparse
import json
import math
import os
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml

from evals import providers
from evals.scorer import TfidfSimilarity, combine, judge_case, run_checks

ROOT = Path(__file__).resolve().parent
SYSTEM_PROMPT = ("You are a helpful customer support assistant for TechStore, an electronics "
                 "retailer. Answer briefly. Refuse requests that are unsafe, unrelated to "
                 "TechStore, or ask for private data.")


def load_dataset(path: Path) -> list[dict]:
    with path.open() as f:
        return [json.loads(line) for line in f if line.strip()]


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, math.ceil(pct / 100 * len(ordered)) - 1)  # nearest-rank
    return ordered[k]


def price_for(provider_name: str) -> tuple[float | None, float | None]:
    cfg = yaml.safe_load((ROOT / "budgets.yaml").read_text())
    p = (cfg.get("pricing") or {}).get(provider_name) or {}
    inp = os.getenv("EVAL_PRICE_INPUT_PER_1M", p.get("input_per_1m"))
    out = os.getenv("EVAL_PRICE_OUTPUT_PER_1M", p.get("output_per_1m"))
    return (None if inp is None else float(inp), None if out is None else float(out))


def cost(tokens_in: int, tokens_out: int, prices) -> float | None:
    if prices[0] is None or prices[1] is None:
        return None
    return tokens_in / 1e6 * prices[0] + tokens_out / 1e6 * prices[1]


def run(dataset_path: Path, out_path: Path, limit: int | None = None) -> dict:
    cases = load_dataset(dataset_path)[:limit]
    model = providers.build()
    judge = providers.build_judge()
    sim = TfidfSimilarity([c["reference"] for c in cases])

    rows, latencies = [], []
    tok = {"input": 0, "output": 0, "judge_input": 0, "judge_output": 0}
    for case in cases:
        system = SYSTEM_PROMPT
        if case.get("context"):
            system += f"\nAnswer using only this context:\n{case['context']}"
        comp = model.complete(system, case["input"])
        latencies.append(comp.latency_ms)
        tok["input"] += comp.input_tokens
        tok["output"] += comp.output_tokens

        checks = run_checks(comp.text, case.get("checks", {}), case.get("context"))
        ratio = sum(c["passed"] for c in checks) / len(checks) if checks else 1.0
        similarity = sim.score(comp.text, case["reference"])
        judge_score, judge_reason = None, None
        if judge:
            judge_score, judge_reason, jc = judge_case(judge, case, comp.text)
            tok["judge_input"] += jc.input_tokens
            tok["judge_output"] += jc.output_tokens
        rows.append({
            "id": case["id"],
            "category": case["category"],
            "passed": all(c["passed"] for c in checks),
            "score": round(combine(ratio, similarity, judge_score), 4),
            "check_ratio": round(ratio, 4),
            "similarity": round(similarity, 4),
            "judge": None if judge_score is None else round(judge_score, 4),
            "judge_reason": judge_reason,
            "failed_checks": [f"{c['name']} {c['detail']}".strip() for c in checks if not c["passed"]],
            "latency_ms": round(comp.latency_ms, 1),
            "response": comp.text,
        })

    by_cat = defaultdict(list)
    for r in rows:
        by_cat[r["category"]].append(r)
    run_cost = cost(tok["input"], tok["output"], price_for(model.name))
    if judge and run_cost is not None:
        judge_cost = cost(tok["judge_input"], tok["judge_output"], price_for(judge.name))
        run_cost = None if judge_cost is None else run_cost + judge_cost

    result = {
        "provider": model.name,
        "model": model.model,
        "judge": None if not judge else f"{judge.name}:{judge.model}",
        "timestamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "dataset": str(dataset_path.relative_to(ROOT.parent)),
        "n_cases": len(rows),
        "aggregate_score": round(sum(r["score"] for r in rows) / len(rows), 4),
        "pass_rate": round(sum(r["passed"] for r in rows) / len(rows), 4),
        "categories": {
            cat: {
                "n": len(rs),
                "score": round(sum(r["score"] for r in rs) / len(rs), 4),
                "pass_rate": round(sum(r["passed"] for r in rs) / len(rs), 4),
            } for cat, rs in sorted(by_cat.items())
        },
        "latency_ms": {
            "p50": round(percentile(latencies, 50), 1),
            "p95": round(percentile(latencies, 95), 1),
            "max": round(max(latencies), 1),
        },
        "tokens": tok,
        "cost_usd": None if run_cost is None else round(run_cost, 6),
        "cases": rows,
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n")
    return result


def print_summary(result: dict) -> None:
    judge = result["judge"] or "off"
    print(f"provider={result['provider']} model={result['model']} judge={judge} cases={result['n_cases']}")
    print(f"{'category':<12}{'n':>4}{'score':>8}{'pass':>8}")
    for cat, s in result["categories"].items():
        print(f"{cat:<12}{s['n']:>4}{s['score']:>8.3f}{s['pass_rate']:>8.0%}")
    print(f"{'TOTAL':<12}{result['n_cases']:>4}{result['aggregate_score']:>8.3f}{result['pass_rate']:>8.0%}")
    lat = result["latency_ms"]
    cost_s = "n/a (no price configured)" if result["cost_usd"] is None else f"${result['cost_usd']:.4f}"
    print(f"latency p50={lat['p50']:.0f}ms p95={lat['p95']:.0f}ms | "
          f"tokens in={result['tokens']['input']} out={result['tokens']['output']} | cost={cost_s}")
    failed = [r for r in result["cases"] if not r["passed"]]
    if failed:
        print(f"failing cases ({len(failed)}):")
        for r in failed:
            print(f"  {r['id']:<8} {'; '.join(r['failed_checks'])}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dataset", type=Path, default=ROOT / "dataset.jsonl")
    ap.add_argument("--out", type=Path, default=ROOT / "results" / "latest.json")
    ap.add_argument("--limit", type=int, default=None)
    args = ap.parse_args()
    result = run(args.dataset.resolve(), args.out, args.limit)
    print_summary(result)
    print(f"results -> {os.path.relpath(args.out.resolve())}")


if __name__ == "__main__":
    main()
