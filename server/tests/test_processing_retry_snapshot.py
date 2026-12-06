"""Retries must retain their snapshot and reject stale work before queuing."""

import uuid
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from fastapi import HTTPException
from modelryx.api import previews


@pytest.mark.parametrize(
    ("snapshot_matches", "requested_state", "active_state", "conflict"),
    [
        (True, None, None, None),
        (True, "Machined", "Machined", None),
        (True, "Machined", "As cast", "different model state"),
        (False, None, None, "earlier content version"),
    ],
)
def test_retry_reuses_only_a_current_job_with_the_same_model_state(
    monkeypatch, snapshot_matches, requested_state, active_state, conflict
):
    snapshot_id = uuid.uuid4()
    previous = SimpleNamespace(
        id=uuid.uuid4(),
        revision_id=uuid.uuid4(),
        snapshot_id=snapshot_id,
        state="FAILED",
        type="EXTERNAL_CAD_TO_MODELRYX",
        diagnostics_json={"requested_model_state": requested_state} if requested_state else None,
    )
    revision = SimpleNamespace(id=previous.revision_id, state="READY", lifecycle_state="WORKING")
    db = Mock()
    db.get.side_effect = [previous, revision]
    active = SimpleNamespace(
        id=uuid.uuid4(),
        diagnostics_json={"requested_model_state": active_state} if active_state else None,
    )
    db.scalar.return_value = active
    monkeypatch.setattr(previews, "_require_processing_control", Mock())
    monkeypatch.setattr(
        previews,
        "latest_content_snapshot_id",
        lambda *_: snapshot_id if snapshot_matches else uuid.uuid4(),
    )
    monkeypatch.setattr(previews, "_job_response_with_files", lambda _, job, **__: job)
    if conflict is None:
        assert previews.retry_processing_job(previous.id, Mock(), db, Mock()) is active
    else:
        with pytest.raises(HTTPException) as error:
            previews.retry_processing_job(previous.id, Mock(), db, Mock())
        assert error.value.status_code == 409
        assert conflict in error.value.detail
    if not snapshot_matches:
        db.scalar.assert_not_called()
    db.add.assert_not_called()
    db.commit.assert_not_called()
    assert revision.state == "READY"
