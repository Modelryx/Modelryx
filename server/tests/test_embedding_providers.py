"""Pluggable embeddings (AI-09): providers, any vector size, size-aware search."""

import hashlib
import json
import uuid

import pytest
from auth_helpers import AUTH
from modelryx import migrate, vector_indexes
from modelryx.core.config import Settings
from modelryx.core.db import SessionLocal, engine
from modelryx.knowledge.generations import config_settings, same_provider
from modelryx.models import AiDocument, Revision
from modelryx.services.ai import SEARCH_DOCUMENT_VERSION, AiGateway, embedding_space
from modelryx.services.embedding_adapters import embedding_api_key, embedding_endpoint
from modelryx.services.vectors import cosine_distance, index_sql, same_size
from pydantic import ValidationError
from sqlalchemy import select, text
from test_assistant_phase31a import _assistant_item


class FakeProvider:
    def __init__(self, monkeypatch, reply):
        self.calls = []
        self.reply = reply
        monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", self.open)

    def open(self, request, timeout):
        body = json.loads(request.data)
        self.calls.append(
            {
                "url": request.full_url,
                "headers": {key.lower(): value for key, value in request.header_items()},
                "body": body,
            }
        )
        payload = json.dumps(self.reply(body)).encode()

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return None

            def read(self, size=-1):
                return payload if size < 0 else payload[:size]

        return Response()


def _openai_rows(count, size):
    return {"data": [{"index": i, "embedding": [0.5] * size} for i in range(count)]}


def test_voyage_sends_input_type_and_output_dimension(monkeypatch) -> None:
    fake = FakeProvider(monkeypatch, lambda body: _openai_rows(len(body["input"]), 1024))
    gateway = AiGateway(
        Settings(
            ai_embedding_provider="voyage",
            ai_embedding_api_key="voyage-key",
            ai_embedding_model="voyage-4",
            ai_embedding_dimensions=1024,
            ai_gateway_api_key="gateway-key",
        )
    )
    assert gateway.embedding_status == "available"
    assert len(gateway.embed(["bracket", "plate"])) == 2
    assert len(gateway.embed_query("steel bracket")) == 1024
    document, query = fake.calls
    assert document["url"] == "https://api.voyageai.com/v1/embeddings"
    assert document["headers"]["authorization"] == "Bearer voyage-key"
    assert document["body"]["input_type"] == "document"
    assert document["body"]["output_dimension"] == 1024
    assert query["body"]["input_type"] == "query"


def test_gemini_batches_with_task_type_and_its_own_key(monkeypatch) -> None:
    fake = FakeProvider(
        monkeypatch,
        lambda body: {"embeddings": [{"values": [0.1] * 768} for _ in body["requests"]]},
    )
    gateway = AiGateway(
        Settings(
            ai_embedding_provider="gemini",
            ai_embedding_api_key="gemini-key",
            ai_embedding_model="gemini-embedding-001",
            ai_embedding_dimensions=768,
        )
    )
    gateway.embed(["a", "b", "c"])
    gateway.embed_query("question")
    document, query = fake.calls
    assert document["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        "gemini-embedding-001:batchEmbedContents"
    )
    assert document["headers"]["x-goog-api-key"] == "gemini-key"
    assert "authorization" not in document["headers"]
    first = document["body"]["requests"][0]
    assert first["model"] == "models/gemini-embedding-001"
    assert first["taskType"] == "RETRIEVAL_DOCUMENT"
    assert first["outputDimensionality"] == 768
    assert len(document["body"]["requests"]) == 3
    assert query["body"]["requests"][0]["taskType"] == "RETRIEVAL_QUERY"


def test_ollama_runs_locally_without_a_key(monkeypatch) -> None:
    fake = FakeProvider(
        monkeypatch, lambda body: {"embeddings": [[0.2] * 768 for _ in body["input"]]}
    )
    settings = Settings(
        ai_embedding_provider="ollama",
        ai_embedding_base_url="http://embeddings-host:11434/",
        ai_embedding_model="embeddinggemma",
        ai_embedding_dimensions=768,
        ai_embedding_send_dimensions=False,
        ai_gateway_api_key="gateway-key",
    )
    AiGateway(settings).embed(["part"])
    call = fake.calls[0]
    assert call["url"] == "http://embeddings-host:11434/api/embed"
    assert call["body"] == {"model": "embeddinggemma", "input": ["part"]}
    assert "authorization" not in call["headers"]


def test_wrong_vector_size_is_rejected(monkeypatch) -> None:
    FakeProvider(monkeypatch, lambda body: {"embeddings": [[0.2] * 512 for _ in body["input"]]})
    gateway = AiGateway(
        Settings(
            ai_embedding_provider="ollama",
            ai_embedding_model="embeddinggemma",
            ai_embedding_dimensions=768,
        )
    )
    with pytest.raises(Exception) as error:
        gateway.embed(["part"])
    assert getattr(error.value, "status_code", None) == 502


def test_keys_never_leave_their_provider() -> None:
    gateway_only = Settings(
        ai_gateway_base_url="http://gateway.test/v1",
        ai_gateway_api_key="gateway-key",
        ai_embedding_model="m",
    )
    assert embedding_api_key(gateway_only) == "gateway-key"
    other_url = gateway_only.model_copy(update={"ai_embedding_base_url": "http://other.test/v1"})
    assert embedding_endpoint(other_url) == "http://other.test/v1"
    assert embedding_api_key(other_url) is None
    voyage_without_key = gateway_only.model_copy(update={"ai_embedding_provider": "voyage"})
    assert embedding_api_key(voyage_without_key) is None
    assert AiGateway(voyage_without_key).embedding_status == "not_configured"
    blocked = voyage_without_key.model_copy(
        update={
            "ai_embedding_api_key": "k",
            "ai_embedding_allowed_origins": ["http://gateway.test"],
        }
    )
    assert AiGateway(blocked).embedding_status == "blocked"


def test_dimensions_are_configurable_within_pgvector_limits() -> None:
    assert Settings(ai_embedding_dimensions=768).ai_embedding_dimensions == 768
    assert Settings(ai_embedding_dimensions=3072).ai_embedding_dimensions == 3072
    with pytest.raises(ValidationError):
        Settings(ai_embedding_dimensions=4001)


def test_existing_embedding_space_keeps_its_identity() -> None:
    settings = Settings(
        ai_gateway_base_url="http://gateway.test/v1/",
        ai_embedding_model="text-embedding-3-small",
    )
    legacy = hashlib.sha256(
        json.dumps(
            {
                "endpoint": "http://gateway.test/v1",
                "model": "text-embedding-3-small",
                "version": "1",
                "dimensions": 1536,
                "preprocessing": SEARCH_DOCUMENT_VERSION,
                "chunking": "revision-documents-v1",
            },
            sort_keys=True,
        ).encode()
    ).hexdigest()
    assert embedding_space(settings) == legacy
    assert embedding_space(settings.model_copy(update={"ai_embedding_dimensions": 768})) != legacy
    voyage = settings.model_copy(
        update={
            "ai_embedding_provider": "voyage",
            "ai_embedding_base_url": "http://gateway.test/v1",
        }
    )
    assert embedding_space(voyage) != legacy


def test_legacy_generations_read_as_1536_openai_compatible() -> None:
    settings = Settings(ai_gateway_base_url="http://gateway.test/v1", ai_embedding_model="m")
    legacy = {"model": "m", "version": "1", "endpoint": "http://gateway.test/v1", "space": "x"}
    assert same_provider(legacy, settings)
    assert config_settings(legacy)["ai_embedding_dimensions"] == 1536
    assert not same_provider(
        legacy, settings.model_copy(update={"ai_embedding_provider": "ollama"})
    )
    sized = {**legacy, "provider": "openai_compatible", "dimensions": 768}
    assert config_settings(sized)["ai_embedding_dimensions"] == 768


def test_vectors_of_different_sizes_share_the_columns_and_search_by_size() -> None:
    _, revision_id = _assistant_item()
    keys = {768: f"ai09-768-{uuid.uuid4().hex}", 1536: f"ai09-1536-{uuid.uuid4().hex}"}
    keys[3072] = f"ai09-3072-{uuid.uuid4().hex}"
    with SessionLocal() as db:
        revision = uuid.UUID(revision_id)
        item_id = db.get(Revision, revision).part_id
        for size, key in keys.items():
            db.add(
                AiDocument(
                    item_id=item_id,
                    revision_id=revision,
                    chunk_key=key,
                    title=key,
                    content=key,
                    metadata_json={},
                    embedding=[1.0] + [0.0] * (size - 1),
                    embedding_model="m",
                    content_sha256="0" * 64,
                )
            )
        db.commit()
        for size, key in keys.items():
            query = [1.0] + [0.0] * (size - 1)
            rows = db.execute(
                select(AiDocument.chunk_key, cosine_distance(AiDocument.embedding, query, size))
                .where(
                    AiDocument.chunk_key.in_(keys.values()), same_size(AiDocument.embedding, size)
                )
                .order_by(cosine_distance(AiDocument.embedding, query, size))
            ).all()
            assert [row[0] for row in rows] == [key]
            assert rows[0][1] == pytest.approx(0.0, abs=1e-6)


def test_vector_index_command_adds_sizes_without_schema_drift(capsys) -> None:
    assert "halfvec_cosine_ops" in index_sql("ai_documents", 3072)
    with pytest.raises(ValueError):
        index_sql("parts", 768)
    try:
        assert vector_indexes.main(["ensure", "--dimensions", "768"]) == 0
        assert vector_indexes.main(["list"]) == 0
        listed = capsys.readouterr().out
        assert "ix_ai_documents_embedding_768_hnsw" in listed
        assert "ix_knowledge_chunks_embedding_1536_hnsw" in listed
        with engine.connect() as connection:
            assert migrate.schema_differences(connection) == []
    finally:
        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            for table in ("ai_documents", "knowledge_chunks"):
                connection.execute(text(f"DROP INDEX IF EXISTS ix_{table}_embedding_768_hnsw"))


def test_status_reports_provider_and_size() -> None:
    from fastapi.testclient import TestClient
    from modelryx.api.main import app

    body = TestClient(app).get("/api/v1/ai/status", headers=AUTH).json()
    assert body["embedding_provider"] == "openai_compatible"
    assert body["embedding_dimensions"] == 1536
