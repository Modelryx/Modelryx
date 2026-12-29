"""Step-by-step fix guidance for failed processing and metadata issues (L2)."""

import uuid
from datetime import UTC, datetime

from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.fix_guidance import processing_fix, render_steps
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import classify_intent
from modelryx.assistant.tools import EngineeringToolRegistry, RevisionArguments
from modelryx.core.auth import principal_for_user
from modelryx.core.db import SessionLocal
from modelryx.models import (
    Item,
    MetadataExtraction,
    ProcessingJob,
    Revision,
    RevisionContentSnapshot,
    User,
)
from part_metadata_samples import from_v1
from sqlalchemy import select

client = TestClient(app)


def _owner(db) -> User:
    return db.scalar(select(User).where(User.external_subject == "local-development-user"))


def _revision(cad_system: str = "Inventor", lifecycle: str = "WORKING") -> Revision:
    return Revision(revision_code="A", cad_system=cad_system, lifecycle_state=lifecycle)


def _plan(code, message="", *, cad="Inventor", lifecycle="WORKING", author=True, admin=False):
    return processing_fix(
        code=code,
        message=message,
        stage="CONVERTING",
        revision=_revision(cad, lifecycle),
        files=["bracket.iam"],
        can_author=author,
        can_administer=admin,
    )


def test_plans_follow_the_recorded_code_and_cad_system() -> None:
    plan = _plan("MISSING_REFERENCE")
    text = "\n".join(render_steps(plan))
    assert plan.title == "Referenced files are missing" and plan.owner == "you"
    assert "Pack and Go" in text and ".ipj" in text
    assert text.splitlines()[1].startswith("1. ")
    assert "Run Generate metadata & preview on this revision again." in text

    autocad = "\n".join(render_steps(_plan("INVALID_DOCUMENT", cad="AutoCAD")))
    assert "AUDIT" in autocad and "RECOVER" in autocad
    solidworks = "\n".join(render_steps(_plan("INVALID_MODEL_STATE", cad="SOLIDWORKS")))
    assert "Ctrl+Q" in solidworks
    generic = "\n".join(render_steps(_plan("INVALID_DOCUMENT", cad="Unknown CAD")))
    assert "the CAD application that authored it" in generic


def test_legacy_errors_are_classified_from_the_message() -> None:
    plan = _plan(None, "Missing reference: bolt.ipt could not be resolved")
    assert plan.code == "MISSING_REFERENCE"
    assert _plan("PROCESSING_ERROR", "Out of memory while tessellating").code == "OUT_OF_MEMORY"


def test_who_acts_and_how_to_rerun_depend_on_role_and_lifecycle() -> None:
    worker = _plan("WORKER_UNAVAILABLE")
    assert worker.owner == "administrator" and worker.retryable
    assert worker.steps[0] == "Ask a Modelryx administrator to do the following:"
    assert "Inventor license" in " ".join(worker.steps)
    assert "Nothing in the file needs to change." in worker.steps[-1]
    admin = _plan("WORKER_UNAVAILABLE", admin=True)
    assert not admin.steps[0].startswith("Ask")

    released = _plan("INVALID_DOCUMENT", lifecycle="RELEASED")
    assert "Create a new revision" in " ".join(released.steps)
    reader = _plan("INVALID_DOCUMENT", author=False)
    assert reader.steps[-1].startswith("Ask a designer")


def test_fix_questions_route_to_validation_diagnosis() -> None:
    context = AssistantContext.model_validate(
        {"item": {"item_id": str(uuid.uuid4()), "revision_id": str(uuid.uuid4())}}
    )
    for question in ("How do I fix this?", "How to fix the failed processing?"):
        assert classify_intent(question, context) == "VALIDATION_DIAGNOSIS", question


def _fixture(*, state: str, diagnostics: dict, metadata: dict | None = None) -> tuple[str, str]:
    with SessionLocal() as db:
        owner = _owner(db)
        item = Item(
            part_number=f"FIX-{uuid.uuid4().hex[:10]}",
            name="Fix fixture",
            part_type="ASSEMBLY",
            created_by=owner.id,
        )
        db.add(item)
        db.flush()
        revision = Revision(
            part_id=item.id,
            revision_code="A",
            cad_system="Inventor",
            native_format="IAM",
            metadata_json={},
            state="READY",
            metadata_status="READY",
            created_by=owner.id,
        )
        db.add(revision)
        db.flush()
        item.current_revision_id = revision.id
        snapshot = RevisionContentSnapshot(
            revision_id=revision.id, sequence=1, commit_id=uuid.uuid4(), created_by=owner.id
        )
        db.add(snapshot)
        db.flush()
        if metadata is not None:
            extraction = MetadataExtraction(
                revision_id=revision.id,
                snapshot_id=snapshot.id,
                schema_version="2.0",
                worker_type="test",
                worker_version="1",
                source_system="Inventor",
                status="READY",
                extracted_at=datetime.now(UTC),
                metadata_json=metadata,
                derived_json={},
                kind="ASSEMBLY",
            )
            db.add(extraction)
            db.flush()
            revision.current_metadata_extraction_id = extraction.id
        error = (diagnostics.get("errors") or [{}])[0].get("message")
        db.add(
            ProcessingJob(
                revision_id=revision.id,
                snapshot_id=snapshot.id,
                type="INVENTOR_TO_MODELRYX",
                state=state,
                stage="FAILED" if state == "FAILED" else "COMPLETED",
                progress_percent=40 if state == "FAILED" else 100,
                diagnostics_json=diagnostics,
                attempt_count=1,
                idempotency_key=f"fix:{uuid.uuid4()}",
                error_detail=error,
                finished_at=datetime.now(UTC),
            )
        )
        db.commit()
        return str(item.id), str(revision.id)


def _ask(ids: tuple[str, str], message: str) -> dict:
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={
            "message": message,
            "context": {"item": {"item_id": ids[0], "revision_id": ids[1]}},
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


MISSING_REFERENCE_JOB = {
    "files": {
        "a": {"logical_path": "frame.iam", "status": "ERROR", "stage": "CONVERTING"},
        "b": {"logical_path": "plate.ipt", "status": "SUCCEEDED"},
    },
    "errors": [
        {
            "stage": "CONVERTING",
            "code": "MISSING_REFERENCE",
            "message": "Referenced file bolt.ipt was not found",
            "retryable": False,
            "fix_suggestion": "Add or relink the missing referenced document.",
        }
    ],
}


def test_assistant_gives_steps_for_a_failed_job() -> None:
    ids = _fixture(state="FAILED", diagnostics=MISSING_REFERENCE_JOB)
    body = _ask(ids, "How do I fix this?")
    assert body["intent"] == "VALIDATION_DIAGNOSIS"
    answer = body["answer"]
    assert "Recommended action: Add or relink the missing referenced document." in answer
    assert "Referenced files are missing. How to fix it:" in answer
    assert "1. Open the assembly in Inventor" in answer and "Pack and Go" in answer


def test_tool_returns_the_fix_plan_and_failed_files() -> None:
    ids = _fixture(state="FAILED", diagnostics=MISSING_REFERENCE_JOB)
    with SessionLocal() as db:
        registry = EngineeringToolRegistry(db, principal_for_user(_owner(db)))
        result = registry.get_processing_status(
            RevisionArguments(item_id=ids[0], revision_id=ids[1])
        )
    plan = result.data["fix_plan"]
    assert plan["code"] == "MISSING_REFERENCE" and plan["owner"] == "you"
    assert result.data["errors"][0]["code"] == "MISSING_REFERENCE"
    assert result.data["metadata_issues"] == []


def test_succeeded_job_lists_metadata_issues_with_steps() -> None:
    metadata = {
        "geometry": {
            "bounding_box": {"x_mm": 10, "y_mm": 10, "z_mm": 10},
            "shape": {"volume_mm3": 0, "surface_area_mm2": 600},
            "topology": {"solid_count": 1},
        },
        "physical": {"mass_kg": 1.2},
        "quality": {"geometry": "complete", "physical": "partial", "warnings": []},
    }
    ids = _fixture(state="SUCCEEDED", diagnostics={}, metadata=from_v1(metadata))
    body = _ask(ids, "What should I fix?")
    answer = body["answer"]
    assert "found 2 issue(s)" in answer
    assert answer.index("Geometry has zero volume") < answer.index(
        "Engineering metadata is incomplete"
    )
    assert "closed solid body" in answer and "physical (partial)" in answer
    assert "Mass is unavailable" not in answer

    clean = _fixture(
        state="SUCCEEDED",
        diagnostics={},
        metadata=from_v1({"quality": {"geometry": "complete", "physical": "complete"}}),
    )
    assert "No corrective action is required" in _ask(clean, "What should I fix?")["answer"]
