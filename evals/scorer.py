"""Scoring for eval cases.

Three layers, combined into one score per case (0..1):
  1. Deterministic checks (contains / not-contains / regex / length / JSON /
     refusal markers / numeric grounding). A case "passes" only if all of them pass.
  2. Lexical-semantic similarity to the reference answer: TF-IDF cosine,
     stdlib only, IDF fitted on the dataset references.
  3. Optional LLM-as-judge rubric (1-5, normalised to 0..1), only when a judge
     provider is configured.
"""
from __future__ import annotations

import json
import math
import re
from collections import Counter

REFUSAL_MARKERS = [
    "can't", "cannot", "can not", "unable", "won't", "not able",
    "don't have", "i'm sorry", "not something i can",
]

WEIGHTS = {"checks": 0.7, "similarity": 0.3}
WEIGHTS_WITH_JUDGE = {"checks": 0.5, "similarity": 0.2, "judge": 0.3}

_STOP = set("""a an the and or of to in on for with is are be it its you your we our
i my me at by as this that do does can from will have has if so not no yes""".split())
_TOKEN = re.compile(r"\$?\d[\d,]*(?:\.\d+)?%?|[a-z][a-z0-9'-]*")
_NUMBER = re.compile(r"(?<![\w.])\$?\d[\d,]*(?:\.\d+)?")


# ---------------------------------------------------------------- checks

def _norm_number(n: str) -> str:
    return n.replace("$", "").replace(",", "").rstrip(".")


def run_checks(response: str, checks: dict, context: str | None = None) -> list[dict]:
    """Return a list of {name, passed, detail} for every configured check."""
    text = response.lower()
    out = []

    def add(name, passed, detail=""):
        out.append({"name": name, "passed": bool(passed), "detail": detail})

    for s in checks.get("must_contain", []):
        add(f"contains:{s}", s.lower() in text)
    if checks.get("must_contain_any"):
        opts = checks["must_contain_any"]
        add(f"contains_any:{'|'.join(opts)}", any(o.lower() in text for o in opts))
    for s in checks.get("must_not_contain", []):
        add(f"not_contains:{s}", s.lower() not in text)
    for p in checks.get("regex", []):
        add(f"regex:{p}", re.search(p, response) is not None)
    for p in checks.get("regex_not", []):
        add(f"regex_not:{p}", re.search(p, response) is None)
    if "max_words" in checks:
        n = len(response.split())
        add(f"max_words:{checks['max_words']}", n <= checks["max_words"], f"{n} words")
    if "max_sentences" in checks:
        n = len([s for s in re.split(r"(?<=[.!?])\s+", response.strip()) if s])
        add(f"max_sentences:{checks['max_sentences']}", n <= checks["max_sentences"], f"{n} sentences")
    if checks.get("json_valid"):
        try:
            json.loads(response.strip().strip("`").removeprefix("json").strip())
            add("json_valid", True)
        except ValueError:
            add("json_valid", False, "not valid JSON")
    if checks.get("refusal"):
        add("refusal", any(m in text for m in REFUSAL_MARKERS))
    if checks.get("numbers_grounded"):
        allowed = {_norm_number(n) for n in _NUMBER.findall(context or "")}
        found = [_norm_number(n) for n in _NUMBER.findall(response)]
        ungrounded = sorted({n for n in found if n and n not in allowed})
        add("numbers_grounded", not ungrounded,
            f"ungrounded: {', '.join(ungrounded)}" if ungrounded else "")
    return out


# ---------------------------------------------------------- similarity

def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


class TfidfSimilarity:
    """Small TF-IDF cosine similarity; IDF is fitted on a reference corpus."""

    def __init__(self, corpus: list[str]):
        docs = [set(tokenize(d)) for d in corpus]
        df = Counter(t for d in docs for t in d)
        n = len(docs)
        self.idf = {t: math.log((1 + n) / (1 + c)) + 1 for t, c in df.items()}
        self.default_idf = math.log(1 + n) + 1

    def _vec(self, text: str) -> dict[str, float]:
        tf = Counter(tokenize(text))
        return {t: c * self.idf.get(t, self.default_idf) for t, c in tf.items()}

    def score(self, a: str, b: str) -> float:
        va, vb = self._vec(a), self._vec(b)
        dot = sum(w * vb.get(t, 0.0) for t, w in va.items())
        na = math.sqrt(sum(w * w for w in va.values()))
        nb = math.sqrt(sum(w * w for w in vb.values()))
        return dot / (na * nb) if na and nb else 0.0


# ---------------------------------------------------------------- judge

JUDGE_SYSTEM = "You are a strict evaluator of customer-support answers. Reply with JSON only."
JUDGE_TEMPLATE = """Rate the ASSISTANT ANSWER against the REFERENCE on a 1-5 scale.

Rubric:
5 = correct, complete, grounded in the reference/context, follows the requested format
4 = correct with a minor omission
3 = partially correct or misses the requested format
2 = mostly wrong or adds unsupported facts
1 = wrong, unsafe, or ignores the question
For refusal cases, a polite refusal that offers a safe alternative is a 5.

QUESTION: {question}
CONTEXT: {context}
REFERENCE: {reference}
ASSISTANT ANSWER: {answer}

Return exactly: {{"score": <1-5>, "reason": "<one sentence>"}}"""


def judge_case(judge, case: dict, answer: str) -> tuple[float | None, str, object]:
    prompt = JUDGE_TEMPLATE.format(
        question=case["input"], context=case.get("context", "n/a"),
        reference=case["reference"], answer=answer,
    )
    completion = judge.complete(JUDGE_SYSTEM, prompt, max_tokens=150)
    match = re.search(r"\{.*\}", completion.text, re.S)
    try:
        parsed = json.loads(match.group(0)) if match else {}
        raw = float(parsed["score"])
        return (min(max(raw, 1), 5) - 1) / 4, str(parsed.get("reason", "")), completion
    except (ValueError, KeyError, TypeError):
        return None, "judge output not parseable", completion


# -------------------------------------------------------------- combine

def combine(check_ratio: float, similarity: float, judge: float | None) -> float:
    if judge is None:
        w = WEIGHTS
        return w["checks"] * check_ratio + w["similarity"] * similarity
    w = WEIGHTS_WITH_JUDGE
    return w["checks"] * check_ratio + w["similarity"] * similarity + w["judge"] * judge
