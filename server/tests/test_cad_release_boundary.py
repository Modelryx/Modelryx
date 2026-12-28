"""Controlled CAD editing stays unpublished and answers only when it is switched on."""

from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import Item


def test_controlled_cad_editing_routes_are_not_published():
    paths = set(app.openapi()["paths"])
    assert "/api/v1/cad/analyze" in paths
    assert not any(
        token in path
        for path in paths
        for token in (
            "cad-sessions", "cad-plans", "cad-executions", "cad-commit-plans", "cad-inspection"
        )
    )


def test_controlled_cad_editing_is_on_by_default(monkeypatch):
    from modelryx.core.config import Settings

    monkeypatch.delenv("MODELRYX_CAD_EDITING_ENABLED", raising=False)
    assert Settings.model_fields["cad_editing_enabled"].default is True
    monkeypatch.setenv("MODELRYX_CAD_EDITING_ENABLED", "false")
    assert Settings().cad_editing_enabled is False


def test_editing_routes_answer_404_unless_switched_on():
    from auth_helpers import AUTH

    client = TestClient(app)
    base = get_settings()
    app.dependency_overrides[get_settings] = lambda: base.model_copy(
        update={"cad_editing_enabled": False}
    )
    try:
        assert client.get("/api/v1/cad/workers", headers=AUTH).status_code == 404
        app.dependency_overrides[get_settings] = lambda: base.model_copy(
            update={"cad_editing_enabled": True}
        )
        assert client.get("/api/v1/cad/workers", headers=AUTH).status_code == 200
    finally:
        app.dependency_overrides.pop(get_settings, None)


def test_processing_rejects_controlled_editing_while_switched_off():
    from types import SimpleNamespace

    import pytest
    from modelryx.services.processing import process_job

    with pytest.raises(RuntimeError, match="Controlled CAD editing is disabled"):
        process_job(
            None,
            SimpleNamespace(type="CAD_SESSION_EXECUTE"),
            get_settings().model_copy(update={"cad_editing_enabled": False}),
        )


def test_native_conversion_requires_matching_worker(monkeypatch):
    from modelryx.services import cad_routing, external_workers

    monkeypatch.setattr(external_workers, "discover_workers", lambda *_: [])
    assert cad_routing.processing_type_for_source("source.FCStd", "FreeCAD", object()) is None


def test_revision_offers_cad_editing_only_with_a_matching_editing_worker(monkeypatch):
    import uuid

    from artifact_helpers import commit_item
    from auth_helpers import AUTH
    from modelryx.cad import registry

    client = TestClient(app)
    item = commit_item(
        client,
        item_number=f"CAD-EDIT-{uuid.uuid4().hex[:6]}",
        name="Editable plate",
        files=[("Plate.FCStd", b"FCStd test bytes")],
    )
    path = f"/api/v1/items/{item['item_id']}/revisions/{item['revision_id']}/action-availability"
    freecad = {"id": "freecad", "capabilities": {"cadSystem": "FreeCAD"}}
    monkeypatch.setattr(registry, "editing_workers", lambda *_: [freecad])
    base = get_settings()
    try:
        app.dependency_overrides[get_settings] = lambda: base.model_copy(
            update={"cad_editing_enabled": False}
        )
        assert client.get(path, headers=AUTH).json()["can_edit_cad"] is False
        app.dependency_overrides[get_settings] = lambda: base.model_copy(
            update={"cad_editing_enabled": True}
        )
        offered = client.get(path, headers=AUTH).json()
        assert (offered["can_edit_cad"], offered["can_make_drawing"]) == (True, False)
        freecad["capabilities"]["editing"] = {"operations": ["drawing.create"]}
        assert client.get(path, headers=AUTH).json()["can_make_drawing"] is True
        with SessionLocal() as db:
            db.get(Item, uuid.UUID(item["item_id"])).part_type = "ASSEMBLY"
            db.commit()
        assert client.get(path, headers=AUTH).json()["can_make_drawing"] is False
        monkeypatch.setattr(registry, "editing_workers", lambda *_: [])
        assert client.get(path, headers=AUTH).json()["can_edit_cad"] is False
    finally:
        app.dependency_overrides.pop(get_settings, None)
