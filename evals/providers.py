"""Model providers for the eval runner.

The default provider is the local mock API (no key, no cost). Real providers are
opt-in through environment variables; no model ID is hardcoded:

    EVAL_PROVIDER=mock        # default, talks to http://localhost:3100
    EVAL_PROVIDER=openai      # any OpenAI-compatible endpoint (OpenAI, vLLM, Ollama...)
        EVAL_MODEL=<model id>  EVAL_BASE_URL=<optional, default https://api.openai.com>
        OPENAI_API_KEY=<key>   (optional for local servers)
    EVAL_PROVIDER=anthropic   # Anthropic Messages API
        EVAL_MODEL=<model id>  ANTHROPIC_API_KEY=<key>
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass

import requests

TIMEOUT_S = 60


@dataclass
class Completion:
    text: str
    latency_ms: float
    input_tokens: int
    output_tokens: int


def _estimate_tokens(text: str) -> int:
    # Rough fallback (~4 chars/token) when the API does not report usage.
    return max(1, len(text) // 4)


class OpenAICompatible:
    def __init__(self, name: str, base_url: str, model: str, api_key: str | None):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key

    def complete(self, system: str, user: str, max_tokens: int = 400) -> Completion:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": 0,
            "max_tokens": max_tokens,
        }
        start = time.perf_counter()
        r = requests.post(f"{self.base_url}/v1/chat/completions", json=body,
                          headers=headers, timeout=TIMEOUT_S)
        latency = (time.perf_counter() - start) * 1000
        r.raise_for_status()
        data = r.json()
        text = data["choices"][0]["message"]["content"] or ""
        usage = data.get("usage") or {}
        return Completion(
            text=text,
            latency_ms=latency,
            input_tokens=usage.get("prompt_tokens") or _estimate_tokens(system + user),
            output_tokens=usage.get("completion_tokens") or _estimate_tokens(text),
        )


class Anthropic:
    name = "anthropic"

    def __init__(self, model: str, api_key: str):
        self.model = model
        self.api_key = api_key

    def complete(self, system: str, user: str, max_tokens: int = 400) -> Completion:
        headers = {
            "x-api-key": self.api_key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "system": system,
            "messages": [{"role": "user", "content": user}],
        }
        start = time.perf_counter()
        r = requests.post("https://api.anthropic.com/v1/messages", json=body,
                          headers=headers, timeout=TIMEOUT_S)
        latency = (time.perf_counter() - start) * 1000
        r.raise_for_status()
        data = r.json()
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        usage = data.get("usage") or {}
        return Completion(
            text=text,
            latency_ms=latency,
            input_tokens=usage.get("input_tokens") or _estimate_tokens(system + user),
            output_tokens=usage.get("output_tokens") or _estimate_tokens(text),
        )


def _require(var: str) -> str:
    value = os.getenv(var)
    if not value:
        raise SystemExit(f"{var} must be set for this provider")
    return value


def build(kind: str | None = None, model_var: str = "EVAL_MODEL"):
    """Build a provider from env vars. `kind` defaults to EVAL_PROVIDER (or mock)."""
    kind = (kind or os.getenv("EVAL_PROVIDER") or "mock").lower()
    if kind == "mock":
        base = os.getenv("LLM_API_URL", "http://localhost:3100")
        return OpenAICompatible("mock", base, "mock-llm-v1", None)
    if kind == "openai":
        base = os.getenv("EVAL_BASE_URL", "https://api.openai.com")
        return OpenAICompatible("openai", base, _require(model_var), os.getenv("OPENAI_API_KEY"))
    if kind == "anthropic":
        return Anthropic(_require(model_var), _require("ANTHROPIC_API_KEY"))
    raise SystemExit(f"Unknown provider: {kind}")


def build_judge():
    """LLM-as-judge is enabled only when EVAL_JUDGE_PROVIDER and its key are set."""
    kind = (os.getenv("EVAL_JUDGE_PROVIDER") or "").lower()
    if not kind:
        return None
    key_var = {"openai": "OPENAI_API_KEY", "anthropic": "ANTHROPIC_API_KEY"}.get(kind)
    if key_var is None or not os.getenv(key_var):
        print(f"[judge] EVAL_JUDGE_PROVIDER={kind} but no API key found; judge disabled")
        return None
    return build(kind, model_var="EVAL_JUDGE_MODEL")
