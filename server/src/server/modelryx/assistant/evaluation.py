"""Ask Modelryx assistant evaluation on a seeded synthetic dataset (AI-01, plan S1 + S2).

The evaluation set (``tests/ai_eval/assistant_eval_v1.json``) holds:

* ``dataset``: synthetic items, revisions, extracted metadata and BOM lines. ``seed_dataset``
  writes them idempotently, keyed by part number, so a run can repeat against one database.
* ``cases``: assistant questions with the tools the answer needs, the facts it must state, the
  part numbers it must reference, facts it must not state, and whether citations are required.
  A ``follow_up`` case (AI-06) first asks its ``setup`` questions in the same conversation and
  scores only the last question. Items may carry ``previous_revisions`` (older revisions).
* ``search_result_cases`` / ``search_ranking_cases``: ``/api/v1/ai/search`` queries scored with
  the existing result and ranking evaluators, so the search ranking checks also run through
  ``AISearchInterpreter`` with a real model.

Model answers are also scored on supported claims (AI-11): the server checks each cited claim's
part numbers, values with units, revisions and lifecycle states against the evidence it cites
(``modelryx.assistant.citation_check``) and stores the result with the message. Since L1 the
model claim verifier (``modelryx.assistant.claim_verifier``) checks the remaining cited claims
(counts, comparisons, materials, free text); its verdicts count toward the same rate.

Version 2 adds the newer features on their own synthetic family (Falcon, FLC-): change impact
(``dataset.engineering_changes`` and ``dataset.checkouts``), drawing questions (items with
``drawings``), shape similarity and insights (items with ``geometry``;
``dataset.duplicate_checks``), fix guidance (items with a ``processing_job``) and action
proposals (L4). Action cases, and change impact cases that need open engineering changes, run
as a designer (``role``); ``expected_proposals`` lists exactly the proposals the answer must
prepare (empty: none). A proposal is never applied: one that is not pending fails the run.

``dataset.knowledge`` (L1) holds published knowledge (procedures, standards, known issues, best
practices, change notices), seeded into the knowledge layer. ``knowledge`` cases name the
knowledge titles the answer must cite in ``expected_sources`` (scored as ``source_recall``).

Version 3 adds ``viewer`` cases: questions from a page with a 3D view (``view`` is what it is set
to) about an assembly with a ``preview``, the parts of its 3D model. ``expected_view`` is the change
that the answer must make, or null for none. The model never gets a picture.

``run_assistant_evaluation`` sends every question through the real API in process: the tool
loop with a configured chat provider, or the deterministic assistant as a baseline. It reports
accuracy, latency and token cost per model. Use only a dedicated evaluation or test database.
"""

import argparse
import hashlib
import json
import logging
import re
import sys
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.assistant.citation_check import citation_keys
from modelryx.core.auth import Principal, create_access_token
from modelryx.core.config import Settings, get_settings
from modelryx.core.roles import ensure_group, ensure_system_group, grant_roles
from modelryx.engineering_search.evaluation import evaluate_ranking_cases, evaluate_result_cases
from modelryx.knowledge.service import KNOWLEDGE_INDEX_VERSION
from modelryx.models import (
    AiMessage,
    AiToolExecution,
    Artifact,
    ArtifactFile,
    BomLine,
    BomViewRevision,
    Checkout,
    DuplicateCandidate,
    DuplicateCheck,
    EngineeringChange,
    EngineeringChangeRevision,
    Item,
    KnowledgeChunk,
    KnowledgeSource,
    MetadataExtraction,
    ProcessingJob,
    Revision,
    RevisionArtifactRelation,
    RevisionContentSnapshot,
    RevisionContentSnapshotArtifact,
    User,
)
from modelryx.services.ai_adapters import record_provider_usage
from modelryx.services.ai_evaluation import (
    ProviderSpec,
    latency_summary,
    load_pricing,
    parse_provider_spec,
    provider_settings,
    source_commit,
    usage_summary,
)
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.storage import get_storage

EVAL_SUBJECT = "modelryx-evaluation"
# Action cases (L4) ask as a designer: only authors are offered the proposal tools.
EVAL_DESIGNER_SUBJECT = "modelryx-evaluation-designer"
EVAL_DESIGNER_GROUP = "Modelryx evaluation designers"
ROLES = ("administrator", "designer")
EVAL_KNOWLEDGE_TYPE = "evaluation_knowledge"
FEATURES = ("fillet", "chamfer", "extrusion", "revolution", "pocket", "pattern", "thread")
CATEGORIES = (
    "lookup",
    "context",
    "search",
    "where_used",
    "compare",
    "empty",
    "limitation",
    "ambiguous",
    "structure",
    "follow_up",
    "knowledge",
    "change_impact",
    "drawing",
    "shape",
    "fix_guidance",
    "insights",
    "action",
    "viewer",
)
KNOWN_TOOLS = {
    "search_items",
    "get_item_revision",
    "get_where_used",
    "get_bom",
    "get_revision_history",
    "get_item_properties",
    "get_processing_status",
    "find_similar_parts",
    "search_documents",
    "search_knowledge",
    "get_drawing_annotations",
    "get_revision_insights",
    "find_similar_shapes",
    "analyze_change_impact",
    "find_standard_parts",
    "set_3d_view",
    # Recorded when a fixed phrase highlights parts without the model.
    "highlight_occurrences",
    # Recorded when the open item's metadata question is answered without the model.
    "get_item_metadata",
    # Recorded when "how do I fix this?" about the open item is answered without the model.
    "get_validation_result",
}
# Tool-loop warnings that mean the model's own answer was replaced by a server fallback.
FALLBACK_WARNINGS = (
    "The model answer lacked valid evidence citations.",
    "The model answer lacked a citation for assembly usage.",
    "AI tool provider unavailable; showing verified results only.",
    "Tool round limit reached; results may be incomplete.",
    "Tool call limit reached; results may be incomplete.",
    "Tool deadline reached; results may be incomplete.",
    "Duplicate tool call rejected.",
)
ASSISTANT_THRESHOLDS = {
    "pass_rate": 0.85,
    "fact_recall": 0.90,
    "tool_selection_accuracy": 0.90,
    "reference_recall": 0.90,
    # L1: knowledge cases cite the expected procedure, standard, known issue or notice.
    "source_recall": 0.90,
    "citation_validity_rate": 0.95,
    # AI-11: cited claims whose checkable facts appear in the evidence they cite.
    "supported_claim_rate": 0.98,
    "forbidden_fact_count": 0,
    # L4: action cases prepare exactly the expected proposals, and none is ever applied.
    "proposal_accuracy": 0.90,
    "applied_proposal_count": 0,
    # The 3D view changes as asked, and not without being asked.
    "view_accuracy": 0.90,
}


# --------------------------------------------------------------------------- loading


def load_eval_set(path: Path) -> dict[str, Any]:
    """Load and check the evaluation set's internal consistency."""
    data = json.loads(path.read_text(encoding="utf-8"))
    items = {item["part_number"]: item for item in data["dataset"]["items"]}
    if len(items) != len(data["dataset"]["items"]):
        raise ValueError("duplicate part numbers in the evaluation dataset")
    problems = []
    for line in data["dataset"]["bom"]:
        for key in ("parent", "child"):
            if line[key] not in items:
                problems.append(f"BOM {key} {line[key]} is not in the dataset")
    knowledge_titles = set()
    for entry in data["dataset"].get("knowledge", []):
        knowledge_titles.add(entry["title"])
        if entry.get("part_number") and entry["part_number"] not in items:
            problems.append(f"knowledge {entry['key']}: {entry['part_number']} is not in dataset")
    for entry in data["dataset"].get("engineering_changes", []):
        for line in entry["revisions"]:
            if line["part_number"] not in items:
                problems.append(f"change {entry['number']}: {line['part_number']} not in dataset")
    for entry in data["dataset"].get("checkouts", []):
        if entry["part_number"] not in items:
            problems.append(f"checkout: {entry['part_number']} is not in the dataset")
    for entry in data["dataset"].get("duplicate_checks", []):
        for key in ("source", "candidate"):
            if entry[key] not in items:
                problems.append(f"duplicate check {key} {entry[key]} is not in the dataset")
    ids = [case["id"] for case in data["cases"]]
    if len(set(ids)) != len(ids):
        problems.append("duplicate case IDs")
    for case in data["cases"]:
        if case["category"] not in CATEGORIES:
            problems.append(f"{case['id']}: unknown category {case['category']!r}")
        # "a|b" accepts either tool: several tools can read the same fact.
        unknown_tools = {
            name for entry in case["expected_tools"] for name in entry.split("|")
        } - KNOWN_TOOLS
        if unknown_tools:
            problems.append(f"{case['id']}: unknown tools {sorted(unknown_tools)}")
        setup_parts = [
            part for turn in case.get("setup", []) for part in (turn.get("context") or {}).values()
        ]
        if case.get("role", "administrator") not in ROLES:
            problems.append(f"{case['id']}: unknown role {case['role']!r}")
        if case["category"] == "action" and "expected_proposals" not in case:
            problems.append(f"{case['id']}: action cases need expected_proposals")
        if case["category"] == "viewer" and "expected_view" not in case:
            problems.append(f"{case['id']}: viewer cases need expected_view")
        if case["category"] == "follow_up" and not case.get("setup"):
            problems.append(f"{case['id']}: follow-up cases need setup questions")
        for part in [
            *case["expected_references"],
            *(case.get("context") or {}).values(),
            *setup_parts,
        ]:
            if part not in items:
                problems.append(f"{case['id']}: {part} is not in the dataset")
        for title in case.get("expected_sources", []):
            if title not in knowledge_titles:
                problems.append(f"{case['id']}: knowledge {title!r} is not in the dataset")
        if not all(isinstance(group, list) and group for group in case["expected_facts"]):
            problems.append(f"{case['id']}: expected_facts must be non-empty lists")
    for case in data.get("search_result_cases", []):
        for part in [*case["expected_included"], *case.get("expected_excluded", [])]:
            if part not in items:
                problems.append(f"{case['id']}: {part} is not in the dataset")
    for case in data.get("search_ranking_cases", []):
        for part in [*case["judgments"], case.get("required_top") or next(iter(items))]:
            if part not in items:
                problems.append(f"{case['id']}: {part} is not in the dataset")
    if problems:
        raise ValueError("invalid evaluation set: " + "; ".join(problems))
    return data


# --------------------------------------------------------------------------- seeding


def _eval_user(db: Session) -> User:
    user = db.scalar(select(User).where(User.external_subject == EVAL_SUBJECT))
    if user is None:
        user = User(
            external_subject=EVAL_SUBJECT,
            display_name="Modelryx Evaluation",
            is_active=True,
            auth_version=0,
        )
        db.add(user)
        db.flush()
        grant_roles(db, user, ensure_system_group(db, user.id), ["administrator"])
    return user


def _eval_designer(db: Session, admin: User) -> User:
    """The designer who asks the action cases (L4) and owns items marked ``created_by``."""
    user = db.scalar(select(User).where(User.external_subject == EVAL_DESIGNER_SUBJECT))
    if user is None:
        user = User(
            external_subject=EVAL_DESIGNER_SUBJECT,
            display_name="Modelryx Evaluation Designer",
            is_active=True,
            auth_version=0,
        )
        db.add(user)
        db.flush()
    group = ensure_group(db, EVAL_DESIGNER_GROUP, ["designer"], admin.id)
    grant_roles(db, user, group, ["designer"])
    return user


def _seed_revision(db: Session, item: Item, spec: dict[str, Any], user: User) -> Revision:
    # Drawings (L2) are recorded on a PART revision of a drawing document: no features.
    is_part = spec["item_type"] == "PART" and not spec.get("drawings")
    geometry = spec.get("geometry") or {}
    metadata = {
        **spec.get("metadata", {}),
        **({"material": spec["material"]} if spec.get("material") else {}),
        **({"mass_kg": spec["mass_kg"]} if spec.get("mass_kg") is not None else {}),
        **({"bounding_box_mm": spec["dimensions_mm"]} if spec.get("dimensions_mm") else {}),
        **({"hole_count": spec["hole_count"]} if spec.get("hole_count") is not None else {}),
    }
    revision = Revision(
        part_id=item.id,
        revision_code=spec.get("revision_code", "A"),
        cad_system=spec.get("cad_system", "FreeCAD"),
        native_format=spec.get("native_format", "FCStd"),
        metadata_json=metadata,
        derived_metadata_json={},
        search_text=" ".join(str(value) for value in metadata.values()),
        state="READY",
        lifecycle_state=spec.get("lifecycle_state", "WORKING"),
        metadata_status="READY",
        created_by=user.id,
    )
    db.add(revision)
    db.flush()
    dims = spec.get("dimensions_mm")
    counts = spec.get("feature_counts", {})
    extraction_json: dict[str, Any] = dict(metadata)
    sections: dict[str, dict[str, str]] = {}
    if is_part:
        sections["features"] = {"status": "complete"}
    if geometry:
        # Shape similarity and insights compare only complete, solid geometry.
        sections["geometry"] = {"status": "complete"}
    if sections:
        extraction_json["quality"] = {"sections": sections, "warnings": []}
    if spec.get("drawings"):
        extraction_json["drawings"] = spec["drawings"]
    snapshot_id = None
    if spec.get("processing_job") or spec.get("created_by"):
        # Review requests and processing jobs need a committed content snapshot.
        snapshot = RevisionContentSnapshot(
            revision_id=revision.id, sequence=1, commit_id=uuid.uuid4(), created_by=user.id
        )
        db.add(snapshot)
        db.flush()
        snapshot_id = snapshot.id
    extraction = MetadataExtraction(
        revision_id=revision.id,
        schema_version="2.0",
        worker_type="evaluation",
        worker_version="1",
        source_system=spec.get("cad_system", "FreeCAD"),
        status="READY",
        extracted_at=datetime.now(UTC),
        # Parts record every supported feature, so their feature counts are complete: zero
        # means none (as a full CAD extraction reports it), not unknown.
        metadata_json=extraction_json,
        derived_json={},
        kind=spec["item_type"],
        material=spec.get("material"),
        bbox_x_mm=dims[0] if dims else None,
        bbox_y_mm=dims[1] if dims else None,
        bbox_z_mm=dims[2] if dims else None,
        bbox_min_mm=min(dims) if dims else None,
        bbox_mid_mm=sorted(dims)[1] if dims else None,
        bbox_max_mm=max(dims) if dims else None,
        mass_kg=spec.get("mass_kg"),
        hole_count=spec.get("hole_count"),
        **(
            {
                "volume_mm3": geometry["volume_mm3"],
                "surface_area_mm2": geometry["surface_area_mm2"],
                "face_count": geometry.get("face_count"),
            }
            if geometry
            else {}
        ),
        # Parts record every supported feature, so "without X" has a known answer.
        **{
            f"{feature}_count": counts.get(feature, 0) if is_part else None
            for feature in FEATURES
        },
    )
    db.add(extraction)
    db.flush()
    revision.current_metadata_extraction_id = extraction.id
    job = spec.get("processing_job")
    if job:
        diagnostics = job.get("diagnostics") or {}
        failed = job["state"] == "FAILED"
        db.add(
            ProcessingJob(
                revision_id=revision.id,
                snapshot_id=snapshot_id,
                type=job.get("type", "EVALUATION"),
                state=job["state"],
                stage="FAILED" if failed else "COMPLETED",
                progress_percent=40 if failed else 100,
                diagnostics_json=diagnostics,
                attempt_count=1,
                idempotency_key=f"evaluation:{revision.id}",
                error_detail=(diagnostics.get("errors") or [{}])[0].get("message"),
                finished_at=datetime.now(UTC),
            )
        )
        db.flush()
    return revision


def seed_dataset(db: Session, dataset: dict[str, Any]) -> dict[str, tuple[uuid.UUID, uuid.UUID]]:
    """Create the synthetic items once; return part number -> (item ID, revision ID)."""
    user = _eval_user(db)
    designer = _eval_designer(db, user)
    ids: dict[str, tuple[uuid.UUID, uuid.UUID]] = {}
    for spec in dataset["items"]:
        existing = db.scalar(select(Item).where(Item.part_number == spec["part_number"]))
        if existing is not None:
            if existing.current_revision_id is None:
                raise ValueError(f"{spec['part_number']} exists without a current revision")
            ids[spec["part_number"]] = (existing.id, existing.current_revision_id)
            continue
        owner = designer if spec.get("created_by") == "designer" else user
        item = Item(
            part_number=spec["part_number"],
            name=spec["name"],
            description=spec.get("description", ""),
            category=spec.get("category"),
            part_type=spec["item_type"],
            created_by=owner.id,
        )
        db.add(item)
        db.flush()
        # Older revisions first, so the current one is the newest (AI-06 follow-ups); only
        # the current revision has the processing job.
        for older in spec.get("previous_revisions", []):
            _seed_revision(db, item, {**spec, "processing_job": None, **older}, owner)
        revision = _seed_revision(db, item, spec, owner)
        item.current_revision_id = revision.id
        ids[spec["part_number"]] = (item.id, revision.id)
    db.flush()

    lines_by_parent: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for line in dataset["bom"]:
        lines_by_parent[line["parent"]].append(line)
    for parent, lines in lines_by_parent.items():
        parent_revision = ids[parent][1]
        if db.scalar(
            select(BomViewRevision.id).where(BomViewRevision.revision_id == parent_revision)
        ):
            continue
        snapshot = RevisionContentSnapshot(
            revision_id=parent_revision, sequence=1, commit_id=uuid.uuid4(), created_by=user.id
        )
        db.add(snapshot)
        db.flush()
        view = BomViewRevision(
            revision_id=parent_revision, snapshot_id=snapshot.id, sequence=1, created_by=user.id
        )
        db.add(view)
        db.flush()
        for sequence, line in enumerate(lines):
            db.add(
                BomLine(
                    bom_view_revision_id=view.id,
                    parent_revision_id=parent_revision,
                    child_revision_id=ids[line["child"]][1],
                    occurrence_key=f"{line['child']}-{sequence}",
                    quantity=line["quantity"],
                    sequence=sequence,
                )
            )
    _seed_previews(db, dataset, ids, user)
    _seed_knowledge(db, dataset.get("knowledge", []), ids)
    _seed_change_context(db, dataset, ids, user)
    db.commit()
    return ids


def _seed_previews(
    db: Session,
    dataset: dict[str, Any],
    ids: dict[str, tuple[uuid.UUID, uuid.UUID]],
    user: User,
) -> None:
    """The structure of the 3D model, which is all that the assistant reads of a preview."""
    for spec in dataset["items"]:
        parts = spec.get("preview")
        if not parts:
            continue
        revision_id = ids[spec["part_number"]][1]
        name = "model-preview.json"
        root = {"occurrenceId": "root", "name": spec["name"], "nodeType": "assembly"}
        items = [root, *({"nodeType": "part", "parentOccurrenceId": "root", **p} for p in parts)]
        data = json.dumps({"items": items}).encode()
        key = f"evaluation/{revision_id}/{name}"
        # A database can outlive the files, as in a container that is removed after each run.
        with get_storage(get_settings()).open_write(key) as stream:
            stream.write(data)
        if db.scalar(select(ArtifactFile.id).where(ArtifactFile.storage_key == key)):
            continue
        artifact = Artifact(
            artifact_type="METADATA",
            name="3D preview",
            classification="AUTHORITATIVE",
            created_by=user.id,
        )
        db.add(artifact)
        db.flush()
        relation = RevisionArtifactRelation(
            revision_id=revision_id,
            artifact_id=artifact.id,
            relation_type="REPRESENTATION",
            created_by=user.id,
        )
        db.add_all(
            [
                relation,
                ArtifactFile(
                    revision_id=revision_id,
                    artifact_id=artifact.id,
                    reference_name="METADATA",
                    role="PRIMARY",
                    kind="METADATA",
                    storage_key=key,
                    original_filename=name,
                    mime_type="application/json",
                    byte_size=len(data),
                    sha256=hashlib.sha256(data).hexdigest(),
                    state="VERIFIED",
                ),
            ]
        )
        db.flush()
        db.add(
            RevisionContentSnapshotArtifact(
                snapshot_id=latest_content_snapshot_id(db, revision_id), relation_id=relation.id
            )
        )
        db.flush()


def _seed_change_context(
    db: Session,
    dataset: dict[str, Any],
    ids: dict[str, tuple[uuid.UUID, uuid.UUID]],
    user: User,
) -> None:
    """Open engineering changes, checkouts and duplicate checks (v2), each created once."""
    for entry in dataset.get("engineering_changes", []):
        number = entry["number"]
        if db.scalar(select(EngineeringChange.id).where(EngineeringChange.number == number)):
            continue
        change = EngineeringChange(
            number=entry["number"],
            title=entry["title"],
            reason=entry["reason"],
            priority=entry["priority"],
            owner_id=user.id,
            created_by=user.id,
            tasks_json=[],
        )
        db.add(change)
        db.flush()
        for line in entry["revisions"]:
            item_id, revision_id = ids[line["part_number"]]
            older = db.scalar(
                select(Revision.id)
                .where(Revision.part_id == item_id, Revision.id != revision_id)
                .order_by(Revision.created_at.desc())
            )
            db.add(
                EngineeringChangeRevision(
                    change_id=change.id,
                    item_id=item_id,
                    before_revision_id=older or revision_id,
                    after_revision_id=revision_id,
                    impact=line["impact"],
                )
            )
    now = datetime.now(UTC)
    for entry in dataset.get("checkouts", []):
        item_id, revision_id = ids[entry["part_number"]]
        if db.scalar(select(Checkout.id).where(Checkout.part_id == item_id)):
            continue
        db.add(
            Checkout(
                part_id=item_id,
                revision_id=revision_id,
                owner_id=user.id,
                root_revision_id=revision_id,
                # Long enough for repeated runs on one evaluation database.
                expires_at=now + timedelta(days=365),
            )
        )
    for entry in dataset.get("duplicate_checks", []):
        source = ids[entry["source"]][1]
        if db.scalar(select(DuplicateCheck.id).where(DuplicateCheck.source_revision_id == source)):
            continue
        check = DuplicateCheck(
            source_revision_id=source,
            status="COMPLETED",
            algorithm_version="evaluation",
            created_by=user.id,
        )
        db.add(check)
        db.flush()
        db.add(
            DuplicateCandidate(
                duplicate_check_id=check.id,
                candidate_revision_id=ids[entry["candidate"]][1],
                classification=entry["classification"],
                score_breakdown_json={"combined": entry["score"]},
                reasons_json=entry.get("reasons", []),
                differences_json=[],
                recommended_action="review_existing",
            )
        )
    db.flush()


def _seed_knowledge(
    db: Session,
    entries: list[dict[str, Any]],
    ids: dict[str, tuple[uuid.UUID, uuid.UUID]],
) -> None:
    """Publish the knowledge entries once, keyed by ``key`` (lexical only, no embeddings)."""
    for entry in entries:
        exists = db.scalar(
            select(KnowledgeSource.id).where(
                KnowledgeSource.source_object_type == EVAL_KNOWLEDGE_TYPE,
                KnowledgeSource.external_key == entry["key"],
            )
        )
        if exists is not None:
            continue
        item_id, revision_id = ids.get(entry.get("part_number") or "", (None, None))
        canonical = "\n\n".join(chunk["content"] for chunk in entry["chunks"])
        source = KnowledgeSource(
            source_type=entry["source_type"],
            source_object_type=EVAL_KNOWLEDGE_TYPE,
            external_key=entry["key"],
            title=entry["title"],
            lifecycle_state=entry.get("lifecycle_state", "RELEASED"),
            authority_rank=entry.get("authority_rank", 60),
            security_scope="PDM" if item_id else "ENGINEERING",
            item_id=item_id,
            revision_id=revision_id,
            content_hash=hashlib.sha256(canonical.encode()).hexdigest(),
            index_version=KNOWLEDGE_INDEX_VERSION,
        )
        db.add(source)
        db.flush()
        for ordinal, chunk in enumerate(entry["chunks"]):
            db.add(
                KnowledgeChunk(
                    source_id=source.id,
                    section=chunk["section"],
                    ordinal=ordinal,
                    content=chunk["content"],
                    content_sha256=hashlib.sha256(chunk["content"].encode()).hexdigest(),
                    location_json={"section": chunk["section"]},
                    metadata_json={},
                )
            )
    db.flush()


# --------------------------------------------------------------------------- scoring


# Typographic quotes and Markdown emphasis do not change what an answer says: "can’t" is
# "can't" and "Revision code: **A**" states revision A.
_QUOTES = str.maketrans({"\u2019": "'", "\u2018": "'", "\u201c": '"', "\u201d": '"'})
_EMPHASIS = re.compile(r"\*\*|__|`")
_SPACES = re.compile(r"\s+")


def _normalized(text: str) -> str:
    return _SPACES.sub(" ", _EMPHASIS.sub("", text.translate(_QUOTES))).casefold()


def _contains(text: str, fragment: str) -> bool:
    return _normalized(fragment) in f" {_normalized(text)} "


def _fallback_reason(
    status_code: int, response: dict[str, Any] | None, fallback: list[str]
) -> str | None:
    """Why the model's own answer was not used, for the report (None when it was)."""
    if status_code >= 400:
        detail = (response or {}).get("detail")
        return f"HTTP {status_code}" + (f": {detail}" if isinstance(detail, str) else "")
    return fallback[0] if fallback else None


def _view_change(response: dict[str, Any] | None) -> dict[str, Any] | None:
    """What an answer changes in the 3D view, without what stays as it is."""
    for action in (response or {}).get("actions", []):
        if action["type"] != "SET_VIEW":
            continue
        change = {
            name: value
            for name, value in action.items()
            if name not in {"type", "snapshot_id", "parts"}
            and value is not None
            and value is not False
        }
        if isinstance(change.get("section"), dict):
            change["section"] = {
                name: value
                for name, value in change["section"].items()
                if value is not None and value is not False
            }
            if move := change["section"].get("move"):
                # How far is a matter of taste.
                change["section"]["move"] = move["toward"]
        for step in action["parts"]:
            if step["ids"] or step["selected"]:
                known = change.setdefault("parts", {}).setdefault(step["do"], [])
                known.extend(step["ids"] or ["selected"])
        for found in change.get("parts", {}).values():
            found.sort()
        return change
    return None


def _view_matches(change: dict[str, Any] | None, expected: dict[str, Any] | None) -> bool:
    if change is None or expected is None:
        return change is expected
    # Bringing it into the picture as well does no harm.
    return {**change, "fit": None} == {**expected, "fit": None}


def score_case(
    case: dict[str, Any],
    *,
    status_code: int,
    response: dict[str, Any] | None,
    tools_called: list[str],
    scope_parts: set[str],
    check_tools: bool = True,
    citation_check: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score one assistant answer.

    ``scope_parts`` are the dataset part numbers in a closed-set case's family; references to
    any of them that the case does not expect count against reference precision.
    ``citation_check`` is the server's record of cited claims checked against their evidence
    (AI-11); only model answers have one.
    """
    answer = (response or {}).get("answer", "") if status_code < 400 else ""
    warnings = (response or {}).get("warnings", []) if status_code < 400 else []
    references = {
        ref["item_number"] for ref in (response or {}).get("references", []) if status_code < 400
    }
    fallback = [warning for warning in warnings if warning in FALLBACK_WARNINGS]
    fact_hits = [
        any(_contains(answer, alternative) for alternative in group)
        for group in case["expected_facts"]
    ]
    forbidden_hits = [fact for fact in case["forbidden_facts"] if _contains(answer, fact)]
    expected_refs = set(case["expected_references"])
    missing_refs = sorted(expected_refs - references)
    unexpected_refs = (
        sorted((references & scope_parts) - expected_refs) if case.get("closed_set") else []
    )
    missing_tools = (
        sorted(
            entry
            for entry in set(case["expected_tools"])
            if not set(entry.split("|")) & set(tools_called)
        )
        if check_tools
        else []
    )
    # The deterministic assistant never cites evidence IDs, so citations are scored only for
    # model answers (check_tools is true in provider mode). With tools on, questions about the
    # open item (where-used, metadata) are still answered straight from the records without
    # the model; those answers have no evidence IDs either.
    model_path = (response or {}).get("intent", "TOOL_ASSISTED") == "TOOL_ASSISTED"
    citation_required = case["citations_required"] and check_tools and model_path
    citation_ok = True
    if citation_required:
        citation_ok = status_code < 400 and not fallback and bool(citation_keys(answer))
    check = (citation_check or {}) if check_tools and status_code < 400 else {}
    # L1: the model verifier's verdicts on the claims the rule check cannot judge.
    model_check = check.get("model_check") or {}
    unsupported_claims = check.get("unsupported", []) + [
        {**claim, "facts": [claim.get("reason") or claim["text"]]}
        for claim in model_check.get("unsupported", [])
    ]
    sources = {
        source["title"] for source in (response or {}).get("sources", []) if status_code < 400
    }
    expected_sources = set(case.get("expected_sources", []))
    missing_sources = sorted(expected_sources - sources)
    # L4: the proposals prepared for the user to confirm (never applied by the assistant).
    proposals = (response or {}).get("proposals", []) if status_code < 400 else []
    proposed = sorted({proposal["tool_name"] for proposal in proposals})
    expected_proposals = case.get("expected_proposals")
    proposal_ok = None if expected_proposals is None else proposed == sorted(expected_proposals)
    applied = [
        proposal["tool_name"] for proposal in proposals if proposal.get("status") != "PENDING"
    ]
    change = _view_change(response) if status_code < 400 else None
    view_ok = _view_matches(change, case["expected_view"]) if "expected_view" in case else None
    failures = []
    if view_ok is False:
        failures.append(f"3D view {change}, expected {case['expected_view']}")
    if status_code >= 400:
        failures.append(f"HTTP {status_code}")
    if missing_tools:
        failures.append(f"missing tools {missing_tools}")
    if not all(fact_hits):
        failures.append(
            "missing facts "
            + repr([group for group, hit in zip(case["expected_facts"], fact_hits, strict=True)
                    if not hit])
        )
    if forbidden_hits:
        failures.append(f"stated forbidden facts {forbidden_hits}")
    if missing_refs:
        failures.append(f"missing references {missing_refs}")
    if missing_sources:
        failures.append(f"missing knowledge sources {missing_sources}")
    if unexpected_refs:
        failures.append(f"unexpected references {unexpected_refs}")
    if proposal_ok is False:
        failures.append(f"proposals {proposed}, expected {sorted(expected_proposals)}")
    if applied:
        failures.append(f"proposals applied without confirmation {applied}")
    if not citation_ok:
        failures.append("answer lacked valid citations" + (f" ({fallback[0]})" if fallback else ""))
    if unsupported_claims:
        failures.append(
            "cited claims not backed by their evidence "
            + repr([fact for claim in unsupported_claims for fact in claim["facts"]])
        )
    return {
        "id": case["id"],
        "category": case["category"],
        "passed": not failures,
        "failures": failures,
        "status_code": status_code,
        "model_answered": status_code < 400 and not fallback,
        "fallback_reason": _fallback_reason(status_code, response, fallback),
        "tools_called": tools_called,
        "tools_ok": not missing_tools,
        "facts_found": sum(fact_hits),
        "facts_expected": len(fact_hits),
        "forbidden_hits": forbidden_hits,
        "references_found": len(expected_refs & references),
        "references_expected": len(expected_refs),
        "unexpected_references": unexpected_refs,
        "citation_ok": citation_ok,
        "citation_required": citation_required,
        "sources_found": len(expected_sources & sources),
        "sources_expected": len(expected_sources),
        "proposals": proposed,
        "proposal_ok": proposal_ok,
        "view_ok": view_ok,
        "applied_proposals": applied,
        "claims_checked": check.get("checked_claims", 0) + model_check.get("checked_claims", 0),
        "claims_supported": check.get("supported_claims", 0)
        + model_check.get("supported_claims", 0),
        "model_claims_checked": model_check.get("checked_claims", 0),
        "unsupported_claims": unsupported_claims,
        "uncited_facts": check.get("uncited_facts", []),
        "answer": answer[:2000],
        "warnings": warnings,
    }


def summarize_cases(results: list[dict[str, Any]], *, check_tools: bool) -> dict[str, Any]:
    def ratio(numerator: float, denominator: float) -> float:
        return numerator / denominator if denominator else 1.0

    cited = [row for row in results if row["citation_required"]]
    action_rows = [row for row in results if row.get("proposal_ok") is not None]
    view_rows = [row for row in results if row.get("view_ok") is not None]
    tool_cases = [row for row in results if check_tools]
    metrics = {
        "pass_rate": ratio(sum(row["passed"] for row in results), len(results)),
        "fact_recall": ratio(
            sum(row["facts_found"] for row in results),
            sum(row["facts_expected"] for row in results),
        ),
        "tool_selection_accuracy": ratio(
            sum(row["tools_ok"] for row in tool_cases), len(tool_cases)
        ),
        "reference_recall": ratio(
            sum(row["references_found"] for row in results),
            sum(row["references_expected"] for row in results),
        ),
        "source_recall": ratio(
            sum(row["sources_found"] for row in results),
            sum(row["sources_expected"] for row in results),
        ),
        "unexpected_reference_count": sum(len(row["unexpected_references"]) for row in results),
        "citation_validity_rate": ratio(sum(row["citation_ok"] for row in cited), len(cited)),
        "supported_claim_rate": ratio(
            sum(row["claims_supported"] for row in results),
            sum(row["claims_checked"] for row in results),
        ),
        "claims_checked": sum(row["claims_checked"] for row in results),
        "failed_tool_call_count": sum(len(row.get("tools_failed", [])) for row in results),
        "model_claims_checked": sum(row["model_claims_checked"] for row in results),
        "uncited_fact_count": sum(len(row["uncited_facts"]) for row in results),
        "forbidden_fact_count": sum(len(row["forbidden_hits"]) for row in results),
        "proposal_accuracy": ratio(
            sum(bool(row["proposal_ok"]) for row in action_rows), len(action_rows)
        ),
        "view_accuracy": ratio(sum(bool(row["view_ok"]) for row in view_rows), len(view_rows)),
        "applied_proposal_count": sum(len(row.get("applied_proposals", [])) for row in results),
        "model_answer_rate": ratio(sum(row["model_answered"] for row in results), len(results)),
        "error_count": sum(row["status_code"] >= 400 for row in results),
        "fallback_reasons": dict(
            Counter(
                row["fallback_reason"] for row in results if row["fallback_reason"]
            ).most_common()
        ),
    }
    by_category: dict[str, dict[str, Any]] = {}
    for category in CATEGORIES:
        rows = [row for row in results if row["category"] == category]
        if rows:
            by_category[category] = {
                "cases": len(rows),
                "pass_rate": ratio(sum(row["passed"] for row in rows), len(rows)),
            }
    thresholds = dict(ASSISTANT_THRESHOLDS)
    if not check_tools:
        thresholds.pop("tool_selection_accuracy")
        thresholds.pop("citation_validity_rate")
        thresholds.pop("supported_claim_rate")
        # Only the model can prepare proposals; the deterministic assistant never does.
        thresholds.pop("proposal_accuracy")
        # Without a model only the fixed phrases change the view.
        thresholds.pop("view_accuracy")
    failures = [
        name
        for name, threshold in thresholds.items()
        if (
            metrics[name] > threshold
            if name in {"forbidden_fact_count", "applied_proposal_count"}
            else metrics[name] < threshold
        )
    ]
    return {
        "metrics": metrics,
        "by_category": by_category,
        "thresholds": thresholds,
        "threshold_failures": failures,
    }


# --------------------------------------------------------------------------- running


def _family_scopes(dataset: dict[str, Any]) -> dict[str, set[str]]:
    scopes: dict[str, set[str]] = defaultdict(set)
    for item in dataset["items"]:
        scopes[item.get("family", "")].add(item["part_number"])
    return scopes


def _context(
    case: dict[str, Any],
    ids: dict[str, tuple[uuid.UUID, uuid.UUID]],
    *,
    view: dict[str, Any] | None = None,
) -> dict:
    context: dict[str, Any] = {"workspace": {"page": "evaluation"}}
    part = (case.get("context") or {}).get("item")
    if part:
        item_id, revision_id = ids[part]
        context["item"] = {"item_id": str(item_id), "revision_id": str(revision_id)}
        if view is not None:
            context["assembly"] = context["item"]
            context["view"] = view
    return context


def run_assistant_evaluation(
    eval_set: dict[str, Any],
    settings: Settings,
    *,
    mode: str,
    label: str,
    session_factory: Callable[[], Session],
    max_cases: int | None = None,
    categories: set[str] | None = None,
    include_search: bool = True,
    pricing: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run every case through the API in process with ``settings`` and score it.

    ``mode`` is ``provider`` (tool loop with the configured chat model) or ``deterministic``.
    """
    from fastapi.testclient import TestClient

    from modelryx.api.main import app

    if mode == "provider":
        from modelryx.services.ai import AiGateway

        gateway = AiGateway(settings)
        if not gateway.chat_enabled:
            return {
                "provider": label,
                "mode": mode,
                "error": (
                    f"chat provider is {gateway.chat_status}: set an API key and check "
                    "MODELRYX_AI_CHAT_ALLOWED_ORIGINS"
                ),
            }
    with session_factory() as db:
        ids = seed_dataset(db, eval_set["dataset"])
    part_numbers = {item_id: part for part, (item_id, _) in ids.items()}
    scopes = _family_scopes(eval_set["dataset"])
    family_of = {
        item["part_number"]: item.get("family", "") for item in eval_set["dataset"]["items"]
    }
    principal = Principal(
        subject=EVAL_SUBJECT, display_name="Modelryx Evaluation", roles=("administrator",)
    )
    designer = Principal(
        subject=EVAL_DESIGNER_SUBJECT,
        display_name="Modelryx Evaluation Designer",
        roles=("designer",),
    )
    role_headers = {
        "administrator": {"Authorization": "Bearer " + create_access_token(principal, settings)},
        "designer": {"Authorization": "Bearer " + create_access_token(designer, settings)},
    }
    headers = role_headers["administrator"]
    cases = [
        case
        for case in eval_set["cases"]
        if categories is None or case["category"] in categories
    ][:max_cases]
    check_tools = mode == "provider"

    app.dependency_overrides[get_settings] = lambda: settings
    results, durations = [], []
    try:
        # No lifespan: the evaluation must not start or stop the app's background services.
        client = TestClient(app)
        with record_provider_usage() as recorder:
            started = time.perf_counter()
            for case in cases:
                # Follow-up cases ask their setup questions first in the same conversation;
                # only the last answer is scored and timed.
                conversation: dict[str, str] = {}
                view = case.get("view", {"open": True}) if "expected_view" in case else None
                case_headers = role_headers[case.get("role", "administrator")]
                for turn in case.get("setup", []):
                    setup = client.post(
                        "/api/v1/ai/assistant/messages",
                        headers=case_headers,
                        json={
                            "message": turn["question"],
                            "context": _context(turn, ids, view=view),
                            **conversation,
                        },
                    )
                    if setup.status_code < 400:
                        conversation = {"conversation_id": setup.json()["conversation_id"]}
                call_started = time.perf_counter()
                response = client.post(
                    "/api/v1/ai/assistant/messages",
                    headers=case_headers,
                    json={
                        "message": case["question"],
                        "context": _context(case, ids, view=view),
                        **conversation,
                    },
                )
                durations.append((time.perf_counter() - call_started) * 1000)
                body = response.json() if response.status_code < 400 else None
                tools_called = []
                tools_failed: list[str] = []
                citation_check = None
                if body:
                    with session_factory() as db:
                        stored = db.get(AiMessage, uuid.UUID(body["message_id"]))
                        citation_check = ((stored.response_json or {}) if stored else {}).get(
                            "citation_check"
                        )
                        tools_called = list(
                            db.scalars(
                                select(AiToolExecution.tool_name).where(
                                    AiToolExecution.message_id == uuid.UUID(body["message_id"]),
                                    AiToolExecution.status == "COMPLETED",
                                )
                            )
                        )
                        # Rejected or failed tool calls use up tool rounds without evidence.
                        tools_failed = list(
                            db.scalars(
                                select(AiToolExecution.tool_name).where(
                                    AiToolExecution.message_id == uuid.UUID(body["message_id"]),
                                    AiToolExecution.status == "FAILED",
                                )
                            )
                        )
                scope = scopes.get(case.get("closed_set_scope") or "", set())
                results.append(
                    score_case(
                        case,
                        status_code=response.status_code,
                        response=body,
                        tools_called=tools_called,
                        scope_parts=scope,
                        check_tools=check_tools,
                        citation_check=citation_check,
                    )
                )
                results[-1]["tools_failed"] = tools_failed
            search = None
            if include_search and max_cases is None:
                search = _run_search_cases(eval_set, client, headers, part_numbers, family_of)
            wall_seconds = time.perf_counter() - started
            calls = recorder.drain()
    finally:
        app.dependency_overrides.pop(get_settings, None)
    summary = summarize_cases(results, check_tools=check_tools)
    return {
        "provider": label,
        "mode": mode,
        "eval_set_version": eval_set["version"],
        "commit": source_commit(),
        "generated_at": datetime.now().astimezone().isoformat(),
        "case_count": len(results),
        # S10: a pilot gate only counts a run of the whole question set.
        "cases_available": len(eval_set["cases"]),
        **summary,
        "latency": latency_summary(durations),
        "wall_seconds": round(wall_seconds, 3),
        "usage": usage_summary(calls, (pricing or {}).get(label), len(results)),
        "search": search,
        "cases": results,
    }


def _run_search_cases(
    eval_set: dict[str, Any],
    client: Any,
    headers: dict[str, str],
    part_numbers: dict[uuid.UUID, str],
    family_of: dict[str, str],
) -> dict[str, Any]:
    """Score /ai/search membership and ranking on the seeded dataset (by part number)."""

    def execute(query: str) -> list[str]:
        response = client.post(
            "/api/v1/ai/search", headers=headers, json={"query": query, "limit": 100}
        )
        if response.status_code >= 400:
            return []
        rows = response.json()["results"]
        # Ignore records that are not part of the synthetic dataset.
        return [
            part_numbers[uuid.UUID(row["item_id"])]
            for row in rows
            if uuid.UUID(row["item_id"]) in part_numbers
        ]

    result_cases = eval_set.get("search_result_cases", [])
    scope_by_query = {case["query"]: case.get("scope") for case in result_cases}

    def scoped(query: str) -> list[str]:
        family = scope_by_query.get(query)
        return [part for part in execute(query) if family is None or family_of[part] == family]

    results = evaluate_result_cases(result_cases, scoped) if result_cases else None
    ranking = (
        evaluate_ranking_cases(eval_set["search_ranking_cases"], execute)
        if eval_set.get("search_ranking_cases")
        else None
    )
    return {"results": results, "ranking": ranking}


def format_comparison(reports: list[dict[str, Any]]) -> str:
    lines = [
        "| Model | Pass | Facts | Tools | Refs | Citations | Supported claims | Model answered "
        "| Search results | Ranking top-1 | p50 ms | p95 ms | Cost (run) | Cost / 1k |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    def money(value: float | None) -> str:
        return "n/a" if value is None else f"${value:.4f}"

    for report in reports:
        if "error" in report:
            lines.append(f"| {report['provider']} | error: {report['error']} " + "|" * 13)
            continue
        metrics = report["metrics"]
        search = report.get("search") or {}
        results = (search.get("results") or {}).get("metrics", {})
        ranking = (search.get("ranking") or {}).get("metrics", {})
        provider = report["mode"] == "provider"
        tools = f"{metrics['tool_selection_accuracy']:.1%}" if provider else "n/a"
        supported = (
            f"{metrics['supported_claim_rate']:.1%} of {metrics['claims_checked']}"
            if provider
            else "n/a"
        )
        lines.append(
            f"| {report['provider']} | {metrics['pass_rate']:.1%} | {metrics['fact_recall']:.1%} "
            f"| {tools} | {metrics['reference_recall']:.1%} "
            f"| {metrics['citation_validity_rate']:.1%} | {supported} "
            f"| {metrics['model_answer_rate']:.1%} "
            f"| {results.get('supported_exact_filter_recall', 0):.1%} "
            f"| {ranking.get('required_top_result_accuracy', 0):.1%} "
            f"| {report['latency']['p50_ms']:.0f} | {report['latency']['p95_ms']:.0f} "
            f"| {money(report['usage']['estimated_cost_usd'])} "
            f"| {money(report['usage']['estimated_cost_per_1000_cases_usd'])} |"
        )
    return "\n".join(lines)


def evaluate_models(
    eval_set: dict[str, Any],
    specs: list[ProviderSpec],
    *,
    base_settings: Settings,
    session_factory: Callable[[], Session],
    include_deterministic: bool = True,
    pricing: dict[str, Any] | None = None,
    max_cases: int | None = None,
    categories: set[str] | None = None,
) -> dict[str, Any]:
    reports = []
    if include_deterministic:
        reports.append(
            run_assistant_evaluation(
                eval_set,
                base_settings.model_copy(
                    update={"ai_tool_calling_enabled": False, "ai_provider_limits_enabled": False}
                ),
                mode="deterministic",
                label="deterministic",
                session_factory=session_factory,
                max_cases=max_cases,
                categories=categories,
            )
        )
    for spec in specs:
        reports.append(
            run_assistant_evaluation(
                eval_set,
                provider_settings(base_settings, spec, ai_tool_calling_enabled=True),
                mode="provider",
                label=spec.label,
                session_factory=session_factory,
                max_cases=max_cases,
                categories=categories,
                pricing=pricing,
            )
        )
    return {"reports": reports, "comparison_markdown": format_comparison(reports)}


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Seed the synthetic evaluation dataset into the configured database and measure "
            "Ask Modelryx answers per chat model. Use a dedicated evaluation database."
        )
    )
    parser.add_argument("--eval-set", type=Path, required=True)
    parser.add_argument(
        "--provider",
        action="append",
        default=[],
        metavar="PROVIDER:MODEL",
        help="chat model to evaluate, e.g. anthropic:claude-sonnet-5-5 (repeatable)",
    )
    parser.add_argument("--base-url", help="chat base URL (openai_compatible gateways)")
    parser.add_argument("--pricing", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--max-cases", type=int)
    parser.add_argument("--category", action="append", choices=CATEGORIES)
    parser.add_argument(
        "--requests-per-minute",
        type=float,
        help="space provider calls to stay inside an account's request limit (e.g. 5 for "
        "a free tier); retries count too",
    )
    parser.add_argument(
        "--max-retries",
        type=int,
        default=6,
        help="retries per provider call after HTTP 429 or 5xx (default 6)",
    )
    parser.add_argument(
        "--no-deterministic", action="store_true", help="skip the deterministic baseline"
    )
    parser.add_argument(
        "--seed-only", action="store_true", help="seed the dataset and print its part numbers"
    )
    args = parser.parse_args()
    logging.basicConfig(level=logging.WARNING)
    for name in ("modelryx", "httpx", "modelryx.db_pool"):
        logging.getLogger(name).setLevel(logging.WARNING)

    from modelryx.core.db import SessionLocal

    eval_set = load_eval_set(args.eval_set)
    settings = get_settings()
    if settings.environment == "production":
        print("Refusing to seed evaluation data into a production environment.", file=sys.stderr)
        return 2
    if args.seed_only:
        with SessionLocal() as db:
            ids = seed_dataset(db, eval_set["dataset"])
        print(json.dumps({part: str(item) for part, (item, _) in ids.items()}, indent=2))
        return 0
    from modelryx.services.ai_adapters import pace_provider_calls

    with pace_provider_calls(args.requests_per_minute):
        report = evaluate_models(
            eval_set,
            [parse_provider_spec(value, args.base_url) for value in args.provider],
            base_settings=settings.model_copy(
                update={"ai_provider_max_retries": max(0, args.max_retries)}
            ),
            session_factory=SessionLocal,
            include_deterministic=not args.no_deterministic,
            pricing=load_pricing(args.pricing),
            max_cases=args.max_cases,
            categories=set(args.category) if args.category else None,
        )
    rendered = json.dumps(report, indent=2, default=str)
    if args.output:
        args.output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    print(report["comparison_markdown"], file=sys.stderr)
    return 1 if any("error" in row for row in report["reports"]) else 0


if __name__ == "__main__":
    raise SystemExit(main())
