import copy
import json
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from auth_helpers import AUTH
from fastapi import HTTPException
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.feature_search import AssemblyFeatureSearch
from modelryx.assistant.query_feedback import capture_features, evidence_available
from modelryx.core.auth import Principal
from modelryx.core.db import SessionLocal
from modelryx.engineering_search.feedback import source_version
from modelryx.engineering_search.feedback_sources import source_versions, versions_available
from modelryx.models import (
    AiConversation,
    AiDocument,
    AiSearchSession,
    Artifact,
    BomLine,
    BomViewRevision,
    Item,
    KnowledgeIndexJob,
    MetadataExtraction,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
    User,
)
from sqlalchemy import delete, event, insert, select, update
from test_ai_feedback import identity
from test_assembly_feature_search import _line, _node
from test_assistant_feedback import candidate, review

client = TestClient(app)


@pytest.fixture(scope="module")
def large_graph():
    owner_id, owner, _ = identity("administrator")
    reader_id, reader, headers = identity()
    token = uuid.uuid4().hex
    ids = [
        (uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()) for _ in range(1000)
    ]
    root_id, root_revision, _, root_snapshot, _ = ids[0]
    bom_id = uuid.uuid4()
    # Bulk test fixtures avoid generating 1,000 unrelated refresh jobs. The
    # application code under test still uses the real authorization and DB rows.
    with SessionLocal() as db:
        db.execute(
            insert(Item.__table__),
            [
                {
                    "id": item,
                    "part_number": f"SCALE-{token}-{index:04}",
                    "name": "Scaling fixture",
                    "part_type": "ASSEMBLY" if index == 0 else "PART",
                    "created_by": owner_id,
                }
                for index, (item, _, _, _, _) in enumerate(ids)
            ],
        )
        db.execute(
            insert(Revision.__table__),
            [
                {
                    "id": revision,
                    "part_id": item,
                    "revision_code": "A",
                    "cad_system": "STEP",
                    "native_format": "STEP",
                    "metadata_json": {},
                    "derived_metadata_json": {},
                    "state": "READY",
                    "created_by": owner_id,
                }
                for item, revision, _, _, _ in ids
            ],
        )
        db.execute(
            insert(RevisionContentSnapshot.__table__),
            [
                row
                for _, revision, old, latest, _ in ids
                for row in [
                    {
                        "id": old,
                        "revision_id": revision,
                        "sequence": 1,
                        "commit_id": uuid.uuid4(),
                        "created_by": owner_id,
                    },
                    {
                        "id": latest,
                        "revision_id": revision,
                        "sequence": 2,
                        "commit_id": uuid.uuid4(),
                        "created_by": owner_id,
                    },
                ]
            ],
        )
        db.execute(
            insert(MetadataExtraction.__table__),
            [
                {
                    "id": extraction,
                    "revision_id": revision,
                    "snapshot_id": latest,
                    "schema_version": "1.0",
                    "worker_type": "test",
                    "worker_version": "1",
                    "source_system": "STEP",
                    "status": "READY",
                    "extracted_at": datetime.now(UTC),
                    "metadata_json": {
                        "quality": {
                            "sections": {
                                "features": {"status": "complete"},
                                "assembly": {"status": "complete"},
                            }
                        }
                    },
                    "derived_json": {},
                    "kind": "ASSEMBLY" if index == 0 else "PART",
                    "hole_count": 0 if index == 0 else 1,
                }
                for index, (_, revision, _, latest, extraction) in enumerate(ids)
            ],
        )
        db.execute(
            update(Revision),
            [
                {"id": revision, "current_metadata_extraction_id": extraction}
                for _, revision, _, _, extraction in ids
            ],
        )
        db.execute(
            update(Item),
            [{"id": item, "current_revision_id": revision} for item, revision, _, _, _ in ids],
        )
        db.execute(
            insert(BomViewRevision.__table__),
            [
                {
                    "id": bom_id,
                    "revision_id": root_revision,
                    "snapshot_id": root_snapshot,
                    "created_by": owner_id,
                }
            ],
        )
        db.execute(
            insert(BomLine.__table__),
            [
                {
                    "id": uuid.uuid4(),
                    "bom_view_revision_id": bom_id,
                    "parent_revision_id": root_revision,
                    "child_revision_id": revision,
                    "occurrence_key": f"child-{index:04}",
                    "quantity": 1,
                    "sequence": index,
                }
                for index, (_, revision, _, _, _) in enumerate(ids[1:], 1)
            ],
        )
        db.commit()
        engine = AssemblyFeatureSearch(db, reader)
        report = engine.count(root_revision, ["hole"])
        assert report.totals["hole"] == 999
        assert report.complete["hole"]
        evidence = capture_features(db, reader, engine)
        assert evidence and len(evidence["source_versions"]) == 1000
    yield SimpleNamespace(
        ids=ids,
        root_id=root_id,
        root=root_revision,
        bom=bom_id,
        owner=owner,
        reader=reader,
        headers=headers,
        reader_id=reader_id,
        evidence=evidence,
    )
    # Remove this large corpus before unrelated generation/search qualification
    # tests run. Keep independently retained audit entries and test identities.
    item_ids, revision_ids = [p[0] for p in ids], [p[1] for p in ids]
    with SessionLocal() as db:
        db.execute(delete(AiSearchSession).where(AiSearchSession.created_by == reader_id))
        db.execute(delete(AiConversation).where(AiConversation.created_by == reader_id))
        db.execute(update(Item).where(Item.id.in_(item_ids)).values(current_revision_id=None))
        db.execute(
            update(Revision)
            .where(Revision.id.in_(revision_ids))
            .values(current_metadata_extraction_id=None)
        )
        db.execute(delete(AiDocument).where(AiDocument.revision_id.in_(revision_ids)))
        db.execute(
            delete(KnowledgeIndexJob).where(KnowledgeIndexJob.source_object_id.in_(revision_ids))
        )
        db.execute(delete(BomLine).where(BomLine.parent_revision_id.in_(revision_ids)))
        db.execute(delete(BomViewRevision).where(BomViewRevision.revision_id.in_(revision_ids)))
        db.execute(
            delete(MetadataExtraction).where(MetadataExtraction.revision_id.in_(revision_ids))
        )
        db.execute(
            delete(RevisionContentSnapshot).where(
                RevisionContentSnapshot.revision_id.in_(revision_ids)
            )
        )
        db.execute(delete(Revision).where(Revision.id.in_(revision_ids)))
        db.execute(delete(Item).where(Item.id.in_(item_ids)))
        db.commit()


def test_thousand_source_verification_uses_bounded_sql_batches(large_graph):
    with SessionLocal() as db:
        statements = []
        connection = db.connection()

        def record(*args):
            if args[2].lstrip().upper().startswith("SELECT"):
                statements.append(args[2])

        event.listen(connection, "before_cursor_execute", record)
        try:
            assert versions_available(
                db, [large_graph.reader, large_graph.owner], large_graph.evidence["source_versions"]
            )
            # Constant per call, independent of source count; +1 is the project-scope lookup.
            assert len(statements) <= 9
            statements.clear()
            assert evidence_available(db, large_graph.reader, large_graph.evidence)
            assert len(statements) <= 11
        finally:
            event.remove(connection, "before_cursor_execute", record)


def test_large_manifest_retains_and_reviews_all_dependencies(large_graph, monkeypatch):
    def discover(engine, features, **kwargs):
        report = engine.count(large_graph.root, features)
        return [report], {}, report.warnings

    monkeypatch.setattr(AssemblyFeatureSearch, "discover", discover)
    response = client.post(
        "/api/v1/ai/query",
        headers=large_graph.headers,
        json={
            "question": "Find parts with holes",
            "retain_for_feedback": True,
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["feedback_available"] is True, response.text
    exchange = {**response.json(), "headers": large_graph.headers}
    feedback = candidate(exchange, share_for_review=True)
    assert feedback["source_count"] == 1000
    assert feedback["sources_truncated"] is True
    assert len(feedback["source_versions"]) == 200
    assert client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH).status_code == 200
    assert review(feedback).status_code == 200
    # Revocation beyond the displayed prefix must still revoke the whole view.
    hidden_revision = large_graph.ids[-1][1]
    with SessionLocal() as db:
        db.execute(update(Revision).where(Revision.id == hidden_revision).values(state="DRAFT"))
        db.commit()
    try:
        body = client.get(f"/api/v1/ai/feedback/{feedback['id']}", headers=AUTH).json()
        assert body["evidence_available"] is False
        assert body["source_count"] == 0
        assert body["assistant"] is None
    finally:
        with SessionLocal() as db:
            db.execute(update(Revision).where(Revision.id == hidden_revision).values(state="READY"))
            db.commit()


def test_fresh_batches_reject_changes_even_with_a_populated_identity_map(large_graph):
    with SessionLocal() as db:
        pointers = large_graph.evidence["source_versions"]
        assert versions_available(db, [large_graph.reader], pointers)
        extraction_id = large_graph.ids[-1][-1]
        with SessionLocal() as writer:
            writer.execute(
                update(MetadataExtraction)
                .where(MetadataExtraction.id == extraction_id)
                .values(hole_count=9)
            )
            writer.commit()
        try:
            assert not versions_available(db, [large_graph.reader], pointers)
        finally:
            with SessionLocal() as writer:
                writer.execute(
                    update(MetadataExtraction)
                    .where(MetadataExtraction.id == extraction_id)
                    .values(hole_count=1)
                )
                writer.commit()


def test_large_manifest_has_a_byte_limit_and_legacy_manifests_stay_bounded(
    large_graph, monkeypatch
):
    evidence = copy.deepcopy(large_graph.evidence)
    encoded = len(json.dumps(evidence, separators=(",", ":")).encode())
    assert encoded < 512 * 1024
    monkeypatch.setattr("modelryx.assistant.query_feedback.MAX_MANIFEST_BYTES", encoded - 1)
    with SessionLocal() as db:
        assert not evidence_available(db, large_graph.reader, evidence)
    monkeypatch.setattr("modelryx.assistant.query_feedback.MAX_MANIFEST_BYTES", 512 * 1024)
    evidence["schema"] = 1
    with SessionLocal() as db:
        assert not evidence_available(db, large_graph.reader, evidence)
        # Small v1 source-only records still use exactly their original hashes.
        evidence["source_versions"] = evidence["source_versions"][1:201]
        evidence["boms"] = []
        assert evidence_available(db, large_graph.reader, evidence)


def test_source_limit_and_byte_limit_skip_retention_without_losing_answer(large_graph, monkeypatch):
    def discover(engine, features, **kwargs):
        report = engine.count(large_graph.root, features)
        return [report], {}, report.warnings

    monkeypatch.setattr(AssemblyFeatureSearch, "discover", discover)
    with SessionLocal() as db:
        before = len(
            list(
                db.scalars(
                    select(AiConversation.id).where(
                        AiConversation.created_by == large_graph.reader_id
                    )
                )
            )
        )
    monkeypatch.setattr("modelryx.assistant.query_feedback.MAX_MANIFEST_BYTES", 1)
    response = client.post(
        "/api/v1/ai/query",
        headers=large_graph.headers,
        json={
            "question": "Find parts with holes",
            "retain_for_feedback": True,
        },
    )
    assert response.status_code == 200, response.text
    assert "999 recorded hole" in response.json()["answer"]
    assert response.json()["feedback_available"] is False
    assert response.json()["message_id"] is None
    with SessionLocal() as db:
        after = len(
            list(
                db.scalars(
                    select(AiConversation.id).where(
                        AiConversation.created_by == large_graph.reader_id
                    )
                )
            )
        )
        assert after == before
        monkeypatch.setattr("modelryx.assistant.query_feedback.MAX_MANIFEST_BYTES", 512 * 1024)
        monkeypatch.setattr("modelryx.assistant.query_feedback.MAX_QUERY_SOURCES", 999)
        engine = AssemblyFeatureSearch(db, large_graph.reader)
        engine.count(large_graph.root, ["hole"])
        assert capture_features(db, large_graph.reader, engine) is None


def test_preloaded_bom_slice_preserves_suppression_parent_and_window_limits(large_graph):
    added = [uuid.uuid4() for _ in range(5)]
    child = large_graph.ids[1][1]
    with SessionLocal() as db:
        db.execute(
            insert(BomLine.__table__),
            [
                {
                    "id": value,
                    "bom_view_revision_id": large_graph.bom,
                    "parent_revision_id": child if index == 4 else large_graph.root,
                    "child_revision_id": child,
                    "occurrence_key": str(value),
                    "sequence": 2000 + index,
                    "is_suppressed": index == 3,
                }
                for index, value in enumerate(added)
            ],
        )
        db.commit()
    try:
        with SessionLocal() as db:
            normal = AssemblyFeatureSearch(db, large_graph.reader).bom(large_graph.root)
            assert len(normal[1]) == 1001
            preloaded = AssemblyFeatureSearch(db, large_graph.reader)
            assert preloaded.preload_feedback_boms(
                large_graph.evidence["source_versions"], [large_graph.root], line_limit=1001
            )
            actual = preloaded.bom(large_graph.root)
            assert [row.id for row in actual[1]] == [row.id for row in normal[1]]
            assert not AssemblyFeatureSearch(db, large_graph.reader).preload_feedback_boms(
                large_graph.evidence["source_versions"], [large_graph.root], line_limit=1000
            )
            assert not evidence_available(db, large_graph.reader, large_graph.evidence)
    finally:
        with SessionLocal() as db:
            db.execute(delete(BomLine).where(BomLine.id.in_(added)))
            db.commit()


@pytest.mark.parametrize("role", ["reader", "engineer", "reviewer", "administrator"])
@pytest.mark.parametrize("owned", [False, True])
@pytest.mark.parametrize("state", ["READY", "DRAFT"])
def test_batch_visibility_matches_the_existing_revision_boundary(role, owned, state):
    actor_id, principal, _ = identity(role)
    other_id, _, _ = identity()
    with SessionLocal() as db:
        item, revision = _node(db, state=state, owner=db.get(User, actor_id if owned else other_id))
        db.commit()
        pointers = [{"item_id": item.id, "revision_id": revision.id}]
        try:
            expected = source_version(db, principal, item.id, revision.id)
        except HTTPException:
            with pytest.raises(HTTPException):
                source_versions(db, [principal], pointers, fresh=True)
        else:
            assert source_versions(db, [principal], pointers, fresh=True) == [expected]


def test_every_principal_must_be_authorized_and_item_only_scopes_stay_compatible():
    owner_id, owner, _ = identity()
    _, stranger, _ = identity()
    with SessionLocal() as db:
        item, revision = _node(db, state="DRAFT", owner=db.get(User, owner_id))
        db.commit()
        pointer = {"item_id": str(item.id), "revision_id": str(revision.id)}
        expected = source_version(db, owner, item.id, revision.id)
        assert not versions_available(db, [owner, stranger], [expected])
        item_only = source_version(db, stranger, item.id, item_only=True)
        assert source_versions(db, [stranger], [{**pointer, "scope": "item"}]) == [item_only]
        with pytest.raises(HTTPException):
            source_versions(db, [], [pointer])


@pytest.mark.parametrize(
    "worker_version,same_source,complete",
    [
        (True, True, True),
        (False, True, False),
        (True, False, False),
    ],
)
def test_preloading_keeps_the_existing_bom_inheritance_proof(worker_version, same_source, complete):
    owner_id, principal, _ = identity("administrator")
    with SessionLocal() as db:
        owner = db.get(User, owner_id)
        _, child = _node(db, holes=2, owner=owner)
        _, parent = _node(db, assembly=True, owner=owner)
        _line(db, parent, child, 3)
        baseline = db.scalar(
            select(RevisionContentSnapshot).where(RevisionContentSnapshot.revision_id == parent.id)
        )
        artifact = Artifact(
            artifact_type="CAD_ASSEMBLY",
            name="source.step",
            classification="AUTHORITATIVE",
            source="USER",
            state="READY",
            created_by=owner_id,
        )
        db.add(artifact)
        db.flush()
        relation = RevisionArtifactRelation(
            revision_id=parent.id,
            artifact_id=artifact.id,
            relation_type="SPECIFICATION",
            is_primary=True,
            created_by=owner_id,
        )
        db.add(relation)
        db.flush()
        db.add(RevisionContentSnapshotArtifact(snapshot_id=baseline.id, relation_id=relation.id))
        current = RevisionContentSnapshot(
            revision_id=parent.id,
            sequence=2,
            commit_id=uuid.uuid4(),
            created_by=owner_id,
            comment=("Worker-derived Artifact publication" if worker_version else "CAD commit"),
        )
        db.add(current)
        db.flush()
        if same_source:
            db.add(RevisionContentSnapshotArtifact(snapshot_id=current.id, relation_id=relation.id))
        db.commit()
        engine = AssemblyFeatureSearch(db, principal)
        report = engine.count(parent.id, ["hole"])
        assert report.complete["hole"] is complete
        evidence = capture_features(db, principal, engine)
        assert evidence_available(db, principal, evidence)
        if complete:
            db.execute(
                delete(RevisionContentSnapshotArtifact).where(
                    RevisionContentSnapshotArtifact.snapshot_id == current.id
                )
            )
            db.commit()
            assert not evidence_available(db, principal, evidence)


@pytest.mark.parametrize("value", [None, True, [{"bad": "pointer"}]])
def test_malformed_version_records_fail_closed(value):
    with SessionLocal() as db:
        assert not versions_available(db, [Principal("reader", "Reader", roles=("reader",))], value)
