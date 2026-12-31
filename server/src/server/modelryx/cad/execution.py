import json
import re
import shutil
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.cad.sessions import extend_session, validate_workspace_key, workspace_object_key
from modelryx.core.audit import record_audit
from modelryx.core.config import Settings
from modelryx.metadata.reading import stored_part_metadata
from modelryx.models import (
    ArtifactFile,
    CADExecution,
    CADOperationPlan,
    CADSession,
    ProcessingJob,
)
from modelryx.services.cad_dependencies import linked_drawing_files
from modelryx.services.cad_remote import (
    EDIT_EXTRA_OUTPUTS,
    EDIT_OUTPUTS,
    NATIVE_PREFERRED_OUTPUTS,
    convert_remote,
)
from modelryx.services.storage import StorageProvider, get_storage, key_name


def run_remote_edit(
    worker, plan, source, package, settings, job, check_cancelled, *, upload_dir=None
) -> None:
    """Edit and convert on the worker that owns the session (edit contract version 1).

    Everything in ``upload_dir`` (the folder of ``source`` by default) goes to the worker.
    """
    # Workers can handle both native drawings and parts.
    edit_kinds = (worker["capabilities"].get("editing") or {}).get("documentKinds") or ["part"]
    is_drawing = source.suffix.casefold() in {".dwg", ".dft"} or "part" not in edit_kinds
    document_kind = "drawing" if "drawing" in edit_kinds and is_drawing else "part"
    convert_remote(
        source,
        upload_dir or source.parent,
        package,
        settings,
        job,
        document_kind,
        check_cancelled,
        lambda *_progress: check_cancelled(),
        endpoint=worker["url"],
        edit_plan=plan,
    )


def _upload_name(original_filename: str, source: Path) -> str:
    name = Path(original_filename.replace("\\", "/")).name
    if (
        not re.fullmatch(r"[^/\\:*?\"<>|\x00-\x1f]{1,200}", name)
        or name.strip(". ") != name
        or Path(name).suffix.casefold() != source.suffix.casefold()
    ):
        return source.name
    return name


def _native_preview(result_dir: Path) -> tuple[Path | None, Path, dict]:
    from modelryx.services.processing import is_valid_glb2, validate_model_preview

    preview_path = result_dir / "model-preview.json"
    validate_model_preview(json.loads(preview_path.read_text(encoding="utf-8")))
    glb_path = result_dir / "model.glb"
    if not glb_path.is_file():
        return None, preview_path, {"glb": "not produced"}
    if not is_valid_glb2(glb_path):
        raise RuntimeError("The CAD worker returned an invalid GLB for the edited part")
    return glb_path, preview_path, {}


def _annotation_pictures(result_dir: Path) -> Path | None:
    """Dimensions and tolerances on the edited model. It is complete without their pictures."""
    from modelryx.services.processing import is_valid_glb2

    pictures = result_dir / NATIVE_PREFERRED_OUTPUTS["pmi"][0]
    return pictures if pictures.is_file() and is_valid_glb2(pictures) else None


def _extra_files(result_dir: Path, operation: str) -> dict[str, Path]:
    """The files that the worker made beside the model of the edited part."""
    found = {}
    for key, role, signature in (
        ("step", "step", b"ISO-10303-21;"),
        ("drawing_pdf", "drawing-pdf", b"%PDF-"),
        ("mesh_stl", "mesh-stl", b""),
        ("mesh_3mf", "mesh-3mf", b"PK"),
        ("size_family", "size-family", b"PK"),
    ):
        path = result_dir / EDIT_EXTRA_OUTPUTS[role][0]
        if not path.is_file():
            continue
        with path.open("rb") as stream:
            if stream.read(len(signature)) != signature:
                raise RuntimeError(f"The CAD worker returned an invalid {role} file")
        found[key] = path
    if operation == "drawing.create" and "drawing_pdf" not in found:
        raise RuntimeError("The CAD worker returned no PDF of the drawing")
    return found


def _workspace(session: CADSession) -> str:
    try:
        return validate_workspace_key(session.workspace_key)
    except ValueError as exc:
        raise RuntimeError(str(exc)) from exc


def _comparison(before: dict, after: dict) -> dict:
    def facts(value: dict) -> dict:
        geometry = value.get("geometry", {})
        topology = geometry.get("topology", {})
        return {
            "material": value.get("physical", {}).get("material", {}).get("name"),
            "volume_mm3": geometry.get("volume_mm3"),
            "surface_area_mm2": geometry.get("surface_area_mm2"),
            "solid_count": topology.get("solid_count"),
            "face_count": topology.get("face_count"),
            "edge_count": topology.get("edge_count"),
            "features": [
                {"id": item["id"], "type": item["type"]}
                for item in value.get("features", {}).get("items", [])
                if item.get("id")
            ],
        }

    before_facts = facts(before)
    after_facts = facts(after)
    return {
        "before": before_facts,
        "after": after_facts,
        "changed": {
            key: {"before": before_facts[key], "after": after_facts[key]}
            for key in before_facts
            if before_facts[key] != after_facts[key]
        },
    }


def validate_native_report(report: dict, output_sha256: str) -> None:
    if report.get("output_sha256") != output_sha256:
        raise RuntimeError("CAD result checksum verification failed")
    if report.get("feature_errors"):
        raise RuntimeError("CAD result contains native feature errors")
    if report.get("requested_postconditions_passed") is not True:
        raise RuntimeError("CAD requested-value postconditions were not verified")
    geometry = report.get("geometry", {})
    solid_count = geometry.get("solid_count") if isinstance(geometry, dict) else None
    # A 2D drawing (AutoCAD title block or parameter edit) has no solids; the worker checked that
    # the edit kept the number of solids it had before.
    minimum = 0 if report.get("document_kind") == "drawing" else 1
    if (
        not isinstance(geometry, dict)
        or geometry.get("all_shapes_valid") is not True
        or type(solid_count) is not int
        or solid_count < minimum
    ):
        raise RuntimeError("CAD result geometry verification failed")


def fail_cad_execution(db: Session, job: ProcessingJob, *, cancelled: bool = False) -> None:
    """Close the isolated edit workflow without changing the authoritative revision."""
    execution = db.scalar(select(CADExecution).where(CADExecution.processing_job_id == job.id))
    plan = db.get(CADOperationPlan, execution.plan_id) if execution else None
    session = db.get(CADSession, plan.session_id) if plan else None
    error = {
        "code": "CANCELLED" if cancelled else "CAD_EXECUTION_FAILED",
        "stage": job.stage,
        "message": job.error_detail,
    }
    if execution is not None:
        # The existing execution contract represents cancellation as a failed execution.
        execution.status = "FAILED"
        execution.error_json = error
        execution.completed_at = datetime.now(UTC)
        execution.result_json = {}
    if plan is not None:
        plan.status = "CANCELLED" if cancelled else "FAILED"
    if session is not None:
        session.status = "CANCELLED" if cancelled else "FAILED"
        session.error_json = error
        session.closed_at = datetime.now(UTC)
        session.lock_version += 1


def process_cad_execution(db: Session, job: ProcessingJob, settings: Settings) -> None:
    from modelryx.services.processing import hold_job_claim

    hold_job_claim(db, job)
    execution = db.scalar(
        select(CADExecution).where(CADExecution.processing_job_id == job.id).with_for_update()
    )
    if execution is None:
        raise RuntimeError("CAD execution is not linked to this processing job")
    plan = db.get(CADOperationPlan, execution.plan_id)
    session = db.get(CADSession, plan.session_id) if plan else None
    if plan is None or session is None:
        raise RuntimeError("CAD execution plan or session is unavailable")
    if execution.status == "SUCCEEDED":
        job.state = "SUCCEEDED"
        job.stage = "COMPLETED"
        job.progress_percent = 100
        job.finished_at = datetime.now(UTC)
        db.commit()
        return
    if execution.status not in {"QUEUED", "RUNNING"} or plan.status not in {
        "CONFIRMED",
        "EXECUTING",
    }:
        raise RuntimeError("CAD execution is not in an executable state")
    workspace_key = _workspace(session)
    storage = get_storage(settings)
    sources = [
        stored.key
        for stored in storage.iter_objects(workspace_key + "/")
        if "/" not in stored.key[len(workspace_key) + 1 :]
        and key_name(stored.key).startswith("source.")
    ]
    if len(sources) != 1:
        raise RuntimeError("CAD execution workspace must contain exactly one native source")
    with tempfile.TemporaryDirectory(prefix="modelryx-cad-execution-") as directory:
        workspace = Path(directory)
        source = storage.download_to(sources[0], workspace / key_name(sources[0]))
        _execute(
            db, job, settings, storage, execution, plan, session, workspace_key, workspace, source
        )


def _execute(
    db: Session,
    job: ProcessingJob,
    settings: Settings,
    storage: StorageProvider,
    execution: CADExecution,
    plan: CADOperationPlan,
    session: CADSession,
    workspace_key: str,
    workspace: Path,
    source: Path,
) -> None:
    """Run the plan in a private local ``workspace`` and publish verified results."""
    artifact = db.get(ArtifactFile, session.source_artifact_id)
    if artifact is None:
        raise RuntimeError("Authoritative CAD source artifact is unavailable")
    from modelryx.services.processing import (
        check_processing_cancelled,
        hold_job_claim,
        materialize_cad_workspace,
        read_converter_package,
        read_worker_metadata_sidecars,
        sha256_file,
        update_stage,
    )

    check_processing_cancelled(db, job)
    if (
        not source.is_file()
        or sha256_file(source) != session.source_sha256
        or storage.sha256(artifact.storage_key) != session.source_sha256
    ):
        raise RuntimeError("CAD source immutability check failed")
    execution.status = "RUNNING"
    execution.started_at = datetime.now(UTC)
    plan.status = "EXECUTING"
    session.status = "EXECUTING"
    # The job may have waited for a long time. Keep the checkout while the CAD system works.
    extend_session(db, session, settings.cad_session_expiry_seconds)
    db.commit()
    # The results go to the shared workspace: a late worker must not replace those of the next one.
    result_dir = workspace / f"execution-{execution.id}-{job.attempt_count}"
    result_dir.mkdir(exist_ok=True)
    plan_path = result_dir / "plan.json"
    output = result_dir / f"result{source.suffix}"
    report_path = result_dir / "native-report.json"
    # Contract output names (services/cad_remote.py OUTPUTS): preview.pfg and its sidecars.
    package = result_dir / "preview.pfg"
    plan_path.write_text(
        json.dumps(
            {
                "operation": plan.operation,
                "target_id": plan.target_id,
                "parameter": plan.parameter,
                "expected_value": plan.expected_value_json["value"],
                "new_value": plan.new_value_json["value"],
                "source_sha256": session.source_sha256,
                **(
                    {"unit": plan.unit}
                    if plan.operation in {"sketch.constraint.set_value", "parameter.set_value"}
                    else {}
                ),
            },
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    update_stage(db, job, "CAD_MUTATING", 20)
    from modelryx.cad.registry import editing_worker

    worker = editing_worker(db, settings, session.worker_id)
    # Everything in the upload folder goes to the worker: the native source, and the models that a
    # Solid Edge drawing links to.
    upload_dir = workspace / "upload"
    upload_dir.mkdir(exist_ok=True)
    linked = linked_drawing_files(db, artifact)
    if linked:
        if sum(file.byte_size for file in [artifact, *linked]) > settings.cad_session_max_bytes:
            raise RuntimeError("The drawing and its linked files exceed the CAD session size limit")
        for file in linked:
            if (
                not storage.exists(file.storage_key)
                or storage.sha256(file.storage_key).casefold() != file.sha256.casefold()
            ):
                raise RuntimeError(f"Linked file failed verification: {file.original_filename}")
        upload = materialize_cad_workspace(storage, artifact, linked, upload_dir)
    else:
        # Under its own file name: AutoCAD and Inventor name the document (and its metadata)
        # after it.
        upload = upload_dir / _upload_name(artifact.original_filename, source)
        shutil.copyfile(source, upload)
    run_remote_edit(
        worker,
        json.loads(plan_path.read_text(encoding="utf-8")),
        upload,
        package,
        settings,
        job,
        lambda: check_processing_cancelled(db, job),
        **({"upload_dir": upload_dir} if linked else {}),
    )
    check_processing_cancelled(db, job)
    edited = package.parent / EDIT_OUTPUTS["edited-source"][0]
    if not edited.is_file() or edited.stat().st_size > settings.cad_session_max_bytes:
        raise RuntimeError("CAD result is missing or exceeds the configured size limit")
    edited.replace(output)
    (package.parent / EDIT_OUTPUTS["edit-report"][0]).replace(report_path)
    hold_job_claim(db, job)
    session.status = "VERIFYING"
    db.commit()
    update_stage(db, job, "CAD_VERIFYING", 75)
    if package.is_file() or not (result_dir / "model-preview.json").is_file():
        glb_path, preview_path, _, diagnostics = read_converter_package(
            package, result_dir, settings
        )
    else:
        # Native-contract workers (Inventor, AutoCAD) return the preview as separate outputs,
        # and the GLB only when they could convert the geometry.
        glb_path, preview_path, diagnostics = _native_preview(result_dir)
    pmi_path = _annotation_pictures(result_dir) if glb_path else None
    extra = _extra_files(result_dir, plan.operation)
    _, part_metadata = read_worker_metadata_sidecars(package)
    report = json.loads(report_path.read_text(encoding="utf-8"))
    validate_native_report(report, sha256_file(output))
    if (
        sha256_file(source) != session.source_sha256
        or storage.sha256(artifact.storage_key) != artifact.sha256
    ):
        raise RuntimeError("CAD source changed during execution")
    from modelryx.models import Revision

    source_revision = db.get(Revision, session.revision_id)
    before = stored_part_metadata(
        (source_revision.derived_metadata_json or {}).get("partMetadata")
        if source_revision
        else None
    )
    comparison = _comparison(before, part_metadata)
    # Publish results to the shared session workspace before the execution is
    # reported, so the API can commit them from any host.
    for path in sorted(result_dir.rglob("*")):
        if path.is_file():
            storage.put_file(
                workspace_object_key(workspace_key, path.relative_to(workspace).as_posix()),
                path,
            )
    # Serialize the final cancellation check with the cancellation endpoint. Once this
    # lock is released, the job is terminal and a late request receives a conflict.
    db.scalar(select(ProcessingJob).where(ProcessingJob.id == job.id).with_for_update())
    check_processing_cancelled(db, job)
    execution.result_json = {
        "source_sha256": session.source_sha256,
        "output_sha256": report["output_sha256"],
        "artifacts": {
            "native": str(output.relative_to(workspace)).replace("\\", "/"),
            **(
                {"glb": str(glb_path.relative_to(workspace)).replace("\\", "/")} if glb_path else {}
            ),
            **(
                {"pmi": str(pmi_path.relative_to(workspace)).replace("\\", "/")} if pmi_path else {}
            ),
            **{key: path.relative_to(workspace).as_posix() for key, path in extra.items()},
            "preview": str(preview_path.relative_to(workspace)).replace("\\", "/"),
            "raw_metadata": str(
                package.with_suffix(".cad-raw-metadata.json").relative_to(workspace)
            ).replace("\\", "/"),
            "part_metadata": str(
                package.with_suffix(".part-metadata.json").relative_to(workspace)
            ).replace("\\", "/"),
        },
        "artifact_sha256": {
            "native": sha256_file(output),
            **({"glb": sha256_file(glb_path)} if glb_path else {}),
            **({"pmi": sha256_file(pmi_path)} if pmi_path else {}),
            **{key: sha256_file(path) for key, path in extra.items()},
            "preview": sha256_file(preview_path),
            "raw_metadata": sha256_file(package.with_suffix(".cad-raw-metadata.json")),
            "part_metadata": sha256_file(package.with_suffix(".part-metadata.json")),
        },
        "postconditions": report,
        "comparison": comparison,
        "validation": {
            "engine": "cad-postconditions-v1",
            "passed": True,
            "checks": ["recompute", "feature_errors", "solid_valid", "requested_value"],
        },
        "diagnostics": diagnostics,
    }
    execution.status = "SUCCEEDED"
    execution.completed_at = datetime.now(UTC)
    plan.status = "SUCCEEDED"
    session.status = "READY_TO_REVIEW"
    extend_session(db, session, settings.cad_session_expiry_seconds)
    session.lock_version += 1
    job.state = "SUCCEEDED"
    job.stage = "COMPLETED"
    job.progress_percent = 100
    job.finished_at = datetime.now(UTC)
    record_audit(
        db,
        actor_id=None,
        action="cad_execution.verified",
        entity_type="cad_execution",
        entity_id=execution.id,
        request_id=f"job:{job.id}",
        details={
            "session_id": str(session.id),
            "source_sha256": session.source_sha256,
            "output_sha256": report["output_sha256"],
        },
    )
    db.commit()
