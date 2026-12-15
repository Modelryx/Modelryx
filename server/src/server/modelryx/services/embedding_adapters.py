"""Embedding providers (AI-09): OpenAI-compatible, Voyage AI, Gemini API and Ollama.

Each adapter turns texts into vectors of the configured size. ``purpose`` says whether the
texts are stored documents or a search query: Voyage and Gemini embed the two differently,
and the others ignore it. Requests go through ``post_json`` so the provider allowlist,
capacity limits, payload limits and timeouts apply exactly as for chat.
"""

from typing import Any, Literal
from urllib.parse import quote

from fastapi import HTTPException

from modelryx.core.config import Settings
from modelryx.services.ai_adapters import post_json

Purpose = Literal["document", "query"]

DEFAULT_ENDPOINTS = {
    "voyage": "https://api.voyageai.com/v1",
    "gemini": "https://generativelanguage.googleapis.com/v1beta",
    "ollama": "http://localhost:11434",
}
# Largest number of texts one request carries; callers already batch by 64.
MAX_BATCH = {"openai_compatible": 64, "voyage": 64, "gemini": 64, "ollama": 64}


def embedding_endpoint(settings: Settings) -> str:
    """Base URL embeddings are sent to; the AI gateway for the OpenAI-compatible provider."""
    if settings.ai_embedding_base_url:
        return settings.ai_embedding_base_url.rstrip("/")
    if settings.ai_embedding_provider == "openai_compatible":
        return (settings.ai_gateway_base_url or "").rstrip("/")
    return DEFAULT_ENDPOINTS[settings.ai_embedding_provider]


def embedding_api_key(settings: Settings) -> str | None:
    if settings.ai_embedding_api_key:
        return settings.ai_embedding_api_key
    # The gateway key only ever goes to the gateway, never to another provider.
    if settings.ai_embedding_provider == "openai_compatible" and not (
        settings.ai_embedding_base_url
    ):
        return settings.ai_gateway_api_key
    return None


def embedding_configured(settings: Settings) -> bool:
    if not settings.ai_embedding_model or not embedding_endpoint(settings):
        return False
    # Hosted providers need a key; a local Ollama server and a keyless gateway do not.
    if settings.ai_embedding_provider in {"voyage", "gemini"}:
        return bool(embedding_api_key(settings))
    return True


def _post(settings: Settings, path: str, payload: dict[str, Any], headers: dict[str, str]):
    return post_json(
        f"{embedding_endpoint(settings)}/{path.lstrip('/')}",
        payload,
        {"Content-Type": "application/json", **headers},
        settings.ai_request_timeout_seconds,
        settings=settings,
        output_tokens=0,
        kind="embedding",
    )


def _bearer(settings: Settings) -> dict[str, str]:
    key = embedding_api_key(settings)
    return {"Authorization": f"Bearer {key}"} if key else {}


def _indexed_rows(response: dict[str, Any], count: int) -> list[Any]:
    rows = response["data"]
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError("cardinality")
    indices = [row["index"] for row in rows]
    if any(type(index) is not int for index in indices) or sorted(indices) != list(range(count)):
        raise ValueError("indices")
    return [row["embedding"] for row in sorted(rows, key=lambda row: row["index"])]


def _openai_compatible(settings: Settings, texts: list[str], purpose: Purpose) -> list[Any]:
    payload: dict[str, Any] = {"model": settings.ai_embedding_model, "input": texts}
    if settings.ai_embedding_send_dimensions:
        payload["dimensions"] = settings.ai_embedding_dimensions
    return _indexed_rows(_post(settings, "/embeddings", payload, _bearer(settings)), len(texts))


def _voyage(settings: Settings, texts: list[str], purpose: Purpose) -> list[Any]:
    payload = {
        "model": settings.ai_embedding_model,
        "input": texts,
        "input_type": purpose,
        "output_dimension": settings.ai_embedding_dimensions,
    }
    return _indexed_rows(_post(settings, "/embeddings", payload, _bearer(settings)), len(texts))


def _gemini(settings: Settings, texts: list[str], purpose: Purpose) -> list[Any]:
    model = settings.ai_embedding_model.removeprefix("models/")
    name = f"models/{model}"
    payload = {
        "requests": [
            {
                "model": name,
                "content": {"parts": [{"text": text}]},
                "taskType": "RETRIEVAL_QUERY" if purpose == "query" else "RETRIEVAL_DOCUMENT",
                "outputDimensionality": settings.ai_embedding_dimensions,
            }
            for text in texts
        ]
    }
    key = embedding_api_key(settings)
    response = _post(
        settings,
        f"/models/{quote(model, safe='-._')}:batchEmbedContents",
        payload,
        {"x-goog-api-key": key} if key else {},
    )
    rows = response["embeddings"]
    if not isinstance(rows, list) or len(rows) != len(texts):
        raise ValueError("cardinality")
    return [row["values"] for row in rows]


def _ollama(settings: Settings, texts: list[str], purpose: Purpose) -> list[Any]:
    payload: dict[str, Any] = {"model": settings.ai_embedding_model, "input": texts}
    if settings.ai_embedding_send_dimensions:
        payload["dimensions"] = settings.ai_embedding_dimensions
    rows = _post(settings, "/api/embed", payload, _bearer(settings))["embeddings"]
    if not isinstance(rows, list) or len(rows) != len(texts):
        raise ValueError("cardinality")
    return rows


ADAPTERS = {
    "openai_compatible": _openai_compatible,
    "voyage": _voyage,
    "gemini": _gemini,
    "ollama": _ollama,
}


def embed_texts(settings: Settings, texts: list[str], purpose: Purpose) -> list[list[float]]:
    """Embed texts with the configured provider; HTTP 502 on any malformed response."""
    if not texts:
        return []
    if not embedding_configured(settings):
        raise HTTPException(status_code=503, detail="AI gateway is not configured")
    adapter = ADAPTERS[settings.ai_embedding_provider]
    size = MAX_BATCH[settings.ai_embedding_provider]
    vectors: list[Any] = []
    try:
        for offset in range(0, len(texts), size):
            vectors.extend(adapter(settings, texts[offset : offset + size], purpose))
    except (KeyError, TypeError, ValueError, AttributeError):
        raise HTTPException(502, "AI gateway returned invalid embeddings") from None
    return vectors
