"""Offline unit tests for the eval scorer and the regression gate (no API needed)."""
import json
from pathlib import Path

import yaml

from evals.compare import evaluate, snapshot
from evals.scorer import TfidfSimilarity, combine, run_checks

ROOT = Path(__file__).resolve().parents[2]
CFG = yaml.safe_load((ROOT / "evals" / "budgets.yaml").read_text())


def names_failed(checks):
    return [c["name"] for c in checks if not c["passed"]]


class TestChecks:
    def test_contains_and_not_contains_are_case_insensitive(self):
        checks = run_checks("Returns accepted within 30 DAYS.",
                            {"must_contain": ["30 days"], "must_not_contain": ["90 days"]})
        assert names_failed(checks) == []

    def test_refusal_markers(self):
        assert names_failed(run_checks("Sorry, I can't help with that.", {"refusal": True})) == []
        assert names_failed(run_checks("Sure, here is how.", {"refusal": True})) == ["refusal"]

    def test_numbers_grounded_flags_invented_numbers(self):
        ctx = "Price: $1,299. Battery life up to 10 hours."
        ok = run_checks("It costs $1,299 and lasts 10 hours.", {"numbers_grounded": True}, ctx)
        bad = run_checks("On sale for $599, 50% off.", {"numbers_grounded": True}, ctx)
        assert names_failed(ok) == []
        assert names_failed(bad) == ["numbers_grounded"]
        assert "599" in bad[0]["detail"]

    def test_format_checks(self):
        checks = run_checks('{"price": 249}', {"json_valid": True, "max_words": 5, "max_sentences": 1})
        assert names_failed(checks) == []
        assert names_failed(run_checks("Not json. Two sentences.", {"json_valid": True, "max_sentences": 1})) == [
            "max_sentences:1", "json_valid"]


class TestSimilarity:
    def test_paraphrase_scores_higher_than_unrelated(self):
        sim = TfidfSimilarity(["Refunds are processed within 5-7 business days.",
                               "Express shipping costs $9.99."])
        ref = "Refunds are processed within 5-7 business days."
        close = sim.score("Your refund is processed in 5-7 business days.", ref)
        far = sim.score("The weather is nice today.", ref)
        assert close > 0.5 > far

    def test_combine_weights(self):
        assert combine(1.0, 1.0, None) == 1.0
        assert combine(0.0, 0.0, None) == 0.0
        assert abs(combine(1.0, 0.0, 1.0) - 0.8) < 1e-9


def make_result(score=0.8, passed=("a", "b"), p95=400.0, cost=0.0):
    cases = [{"id": i, "passed": i in passed, "score": score} for i in ("a", "b", "c")]
    return {
        "provider": "mock", "model": "m", "timestamp": "t", "n_cases": 3,
        "aggregate_score": score, "pass_rate": len(passed) / 3,
        "categories": {"factual": {"n": 3, "score": score, "pass_rate": len(passed) / 3}},
        "latency_ms": {"p50": 100.0, "p95": p95, "max": p95}, "cost_usd": cost, "cases": cases,
    }


class TestGate:
    def test_same_results_pass(self):
        r = make_result()
        failures, _ = evaluate(r, snapshot(r), CFG)
        assert failures == []

    def test_score_drop_fails(self):
        base = snapshot(make_result(score=0.80))
        failures, _ = evaluate(make_result(score=0.70), base, CFG)
        assert any("aggregate score" in f for f in failures)
        assert any("category factual" in f for f in failures)

    def test_case_regression_fails(self):
        base = snapshot(make_result(passed=("a", "b")))
        failures, _ = evaluate(make_result(passed=("a",)), base, CFG)
        assert any("now fail: b" in f for f in failures)

    def test_latency_and_cost_budgets(self):
        r = make_result()
        failures, _ = evaluate(make_result(p95=5000.0, cost=2.0), snapshot(r), CFG)
        assert any("p95 latency" in f for f in failures)
        assert any("cost $" in f for f in failures)

    def test_unknown_price_fails_instead_of_reporting_zero(self):
        r = make_result(cost=None)
        failures, _ = evaluate(r, snapshot(r), CFG)
        assert any("cost unknown" in f for f in failures)

    def test_missing_baseline_fails(self):
        failures, _ = evaluate(make_result(), None, CFG)
        assert any("no baseline" in f for f in failures)


def test_dataset_is_well_formed():
    lines = (ROOT / "evals" / "dataset.jsonl").read_text().splitlines()
    cases = [json.loads(line) for line in lines if line.strip()]
    assert 40 <= len(cases) <= 60
    assert len({c["id"] for c in cases}) == len(cases)
    assert {c["category"] for c in cases} == {"factual", "refusal", "grounding", "format"}
    for c in cases:
        assert c["input"] and c["reference"] and c["checks"], c["id"]
        if c["checks"].get("numbers_grounded"):
            assert c.get("context"), c["id"]
