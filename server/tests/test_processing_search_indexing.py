"""Publication must not wait for or fail because of search providers."""

import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from modelryx.core.config import Settings
from modelryx.services.processing import index_ai_best_effort


@pytest.mark.parametrize("failure", [None, "enqueue", "commit"])
def test_publication_schedules_refresh_without_changing_cad_state(monkeypatch, failure):
    db = Mock()
    revision = SimpleNamespace(id=uuid.uuid4(), state="READY")
    enqueue = Mock()
    if failure == "enqueue":
        enqueue.side_effect = RuntimeError("queue unavailable")
    if failure == "commit":
        db.commit.side_effect = RuntimeError("commit unavailable")
    monkeypatch.setattr("modelryx.knowledge.refresh.enqueue_refresh", enqueue)
    provider = Mock()
    monkeypatch.setattr("modelryx.services.ai.AiGateway.embed", provider)
    index_ai_best_effort(db, revision, Settings())
    enqueue.assert_called_once_with(db, revision.id)
    provider.assert_not_called()
    assert revision.state == "READY"
    assert db.rollback.call_count == int(failure is not None)
