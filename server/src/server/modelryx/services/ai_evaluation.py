"""Shared helpers for measuring chat-provider quality, latency and cost offline.

Used by the engineering search evaluation (``modelryx.engineering_search.evaluation``) and the
assistant evaluation (``modelryx.assistant.evaluation``). Nothing here runs in the API.
"""

import json
import math
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any, get_args

from modelryx.core.config import Settings

PROVIDERS = ("anthropic", "openai", "gemini", "openai_compatible")

# Provider-native environment variables are read after MODELRYX_EVAL_<PROVIDER>_API_KEY.
_KEY_VARIABLES = {
    "anthropic": ("ANTHROPIC_API_KEY",),
    "openai": ("OPENAI_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    "openai_compatible": ("MODELRYX_AI_CHAT_API_KEY",),
}


@dataclass(frozen=True)
class ProviderSpec:
    provider: str
    model: str
    base_url: str | None = None

    @property
    def label(self) -> str:
        return f"{self.provider}:{self.model}"


def parse_provider_spec(value: str, base_url: str | None = None) -> ProviderSpec:
    """Parse ``provider:model`` such as ``anthropic:claude-sonnet-5-5``."""
    provider, separator, model = value.partition(":")
    provider = provider.strip().casefold()
    model = model.strip()
    if not separator or not model:
        raise ValueError(f"expected provider:model, got {value!r}")
    if provider not in PROVIDERS:
        raise ValueError(f"unsupported provider {provider!r}; use one of {', '.join(PROVIDERS)}")
    return ProviderSpec(provider, model, base_url)


def provider_api_key(provider: str, environ: dict[str, str] | None = None) -> str | None:
    environ = os.environ if environ is None else environ
    names = (f"MODELRYX_EVAL_{provider.upper()}_API_KEY", *_KEY_VARIABLES[provider])
    for name in names:
        value = environ.get(name, "").strip()
        if value:
            return value
    return None


def provider_settings(
    base: Settings,
    spec: ProviderSpec,
    *,
    api_key: str | None = None,
    **overrides: Any,
) -> Settings:
    """Return settings that route chat to one provider for an evaluation run.

    The provider capacity ledger is disabled because evaluation runs are operator-initiated
    batch jobs that must not consume or depend on the production admission budget.
    """
    allowed = get_args(Settings.model_fields["ai_chat_provider"].annotation)
    if spec.provider not in allowed:
        raise ValueError(f"unsupported provider {spec.provider!r}")
    key = api_key if api_key is not None else provider_api_key(spec.provider)
    return base.model_copy(
        update={
            "ai_chat_provider": spec.provider,
            "ai_chat_model": spec.model,
            "ai_chat_api_key": key,
            "ai_chat_base_url": spec.base_url,
            "ai_provider_limits_enabled": False,
            **overrides,
        }
    )


@dataclass(frozen=True)
class Price:
    """US dollars per million tokens."""

    input_per_million: float
    output_per_million: float


def load_pricing(path: Path | None) -> dict[str, Price]:
    """Load ``{"provider:model": {"input_per_million": x, "output_per_million": y}}``.

    Keys starting with ``_`` (for notes such as the date prices were checked) are ignored.
    """
    if path is None:
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    prices = {}
    for label, entry in raw.items():
        if label.startswith("_"):
            continue
        prices[label] = Price(
            float(entry["input_per_million"]), float(entry["output_per_million"])
        )
    return prices


def normalized_tokens(usage: dict[str, int]) -> tuple[int, int]:
    """Map OpenAI, Anthropic and Gemini usage fields to (input, output) tokens.

    Cached input is counted at the full input price, so costs are an upper bound.
    """
    if "input_tokens" in usage or "output_tokens" in usage:  # Anthropic
        input_tokens = (
            usage.get("input_tokens", 0)
            + usage.get("cache_creation_input_tokens", 0)
            + usage.get("cache_read_input_tokens", 0)
        )
        return input_tokens, usage.get("output_tokens", 0)
    if "prompt_tokens" in usage or "completion_tokens" in usage:  # OpenAI
        return usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
    # Gemini: thinking tokens are billed as output.
    return (
        usage.get("promptTokenCount", 0) + usage.get("toolUsePromptTokenCount", 0),
        usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0),
    )


def usage_summary(calls: list[dict[str, Any]], price: Price | None, cases: int) -> dict[str, Any]:
    chat_calls = [call for call in calls if call["kind"] == "chat"]
    input_tokens = output_tokens = 0
    for call in chat_calls:
        tokens_in, tokens_out = normalized_tokens(call["usage"])
        input_tokens += tokens_in
        output_tokens += tokens_out
    cost = None
    if price is not None:
        cost = (
            input_tokens * price.input_per_million + output_tokens * price.output_per_million
        ) / 1_000_000
    return {
        "provider_calls": len(chat_calls),
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "estimated_cost_usd": round(cost, 6) if cost is not None else None,
        "estimated_cost_per_1000_cases_usd": (
            round(cost * 1000 / cases, 4) if cost is not None and cases else None
        ),
        "pricing": (
            {
                "input_per_million": price.input_per_million,
                "output_per_million": price.output_per_million,
            }
            if price is not None
            else None
        ),
    }


def percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[max(0, math.ceil(len(ordered) * fraction) - 1)]


def latency_summary(durations_ms: list[float]) -> dict[str, float]:
    return {
        "p50_ms": round(percentile(durations_ms, 0.50), 3),
        "p95_ms": round(percentile(durations_ms, 0.95), 3),
        "max_ms": round(max(durations_ms), 3) if durations_ms else 0.0,
        "mean_ms": round(sum(durations_ms) / len(durations_ms), 3) if durations_ms else 0.0,
    }


def source_commit(environ: dict[str, str] | None = None) -> str | None:
    """The commit a report was produced from, so the S10 pilot gates can match it.

    ``MODELRYX_COMMIT`` wins (images have no .git); otherwise ``git rev-parse`` from this
    checkout. ``None`` when neither is available.
    """
    environ = os.environ if environ is None else environ
    if value := environ.get("MODELRYX_COMMIT", "").strip():
        return value
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=Path(__file__).resolve().parent,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = result.stdout.strip()
    return commit if result.returncode == 0 and commit else None
