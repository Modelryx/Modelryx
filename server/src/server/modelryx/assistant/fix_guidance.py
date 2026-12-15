"""Step-by-step fix guidance for failed processing and metadata issues (L2).

Every plan is chosen from what was recorded, never guessed from free text alone:

* a failed processing job's error ``code`` (set by ``classify_processing_failure`` when the job
  failed; older jobs without one are classified again from the recorded message),
* the failed stage and the per-file diagnostics, which name the files involved,
* the validation rules (``geometry_findings`` and ``metadata_quality_findings``) run on the
  revision's current metadata extraction, for revisions that processed but have issues.

Steps that open the source are written for the revision's CAD system (Inventor, AutoCAD,
SOLIDWORKS, Solid Edge, NX, FreeCAD), and steps only an administrator can take say so when the
person asking is not one. Nothing here changes data: the assistant only explains.
"""

from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy.orm import Session

from modelryx.models import MetadataExtraction, Revision
from modelryx.services.artifact_content import latest_content_snapshot_id
from modelryx.services.processing import classify_processing_failure
from modelryx.validation.models import FindingInput
from modelryx.validation.service import geometry_findings, metadata_quality_findings

Owner = Literal["you", "administrator"]
MAX_ISSUES = 6

_REPAIR: dict[str, list[str]] = {
    "inventor": [
        "Open {files} in Inventor with the same project file (.ipj) your team uses.",
        "Run Manage > Rebuild All and fix every feature the model browser marks with an error "
        "or warning.",
        "Save the file in place (not Save Copy As) so references stay intact.",
    ],
    "autocad": [
        "Open {files} in AutoCAD; if it does not open, use RECOVER instead.",
        "Run AUDIT and answer Yes to fix any errors, then run PURGE to remove unused objects.",
        "Save the drawing.",
    ],
    "solidworks": [
        "Open {files} in SOLIDWORKS and force a full rebuild (Ctrl+Q).",
        "Fix every item listed in the What's Wrong dialog and in the FeatureManager tree.",
        "Save the file.",
    ],
    "solidedge": [
        "Open {files} in Solid Edge.",
        "Fix every feature PathFinder marks as failed or out of date, then update the model.",
        "Save the file.",
    ],
    "nx": [
        "Open {files} in NX and run Update.",
        "Use Analysis > Examine Geometry to find and repair invalid bodies or faces.",
        "Save the part.",
    ],
    "freecad": [
        "Open {files} in FreeCAD and recompute (Ctrl+R).",
        "Fix every object the tree marks with an error, then recompute again until it is clean.",
        "Save the document.",
    ],
}
_REPAIR_DEFAULT = [
    "Open {files} in the CAD application that authored it.",
    "Repair the failed features or errors it reports.",
    "Save a clean copy.",
]

_REFERENCES: dict[str, list[str]] = {
    "inventor": [
        "Open the assembly in Inventor with your project file (.ipj) and note every file the "
        "Resolve Link dialog cannot find.",
        "Locate or replace those files (Design Assistant shows the references of each file).",
        "Package the assembly with Pack and Go so every referenced part, subassembly and the "
        "project file are included.",
    ],
    "autocad": [
        "Open the drawing in AutoCAD and open the External References palette (XREF).",
        "Reload or repath every reference marked Not Found.",
        "Package the drawing with eTransmit so its references are included.",
    ],
    "solidworks": [
        "Open the assembly in SOLIDWORKS and find the missing components it reports.",
        "Locate or replace them, then package everything with Pack and Go.",
    ],
    "solidedge": [
        "Open the assembly in Solid Edge and find the missing links it reports.",
        "Locate or replace them, then package everything with Pack and Go.",
    ],
}
_REFERENCES_DEFAULT = [
    "Open the assembly in its CAD application and note every referenced file it cannot find.",
    "Locate or replace those files and save the assembly.",
    "Collect the assembly and every referenced file into one package.",
]


def cad_key(cad_system: str | None) -> str:
    return "".join((cad_system or "").split()).casefold()


def _files_text(files: list[str]) -> str:
    if not files:
        return "the source file"
    if len(files) <= 3:
        return ", ".join(files)
    return f"{', '.join(files[:3])} and {len(files) - 3} more"


@dataclass
class FixPlan:
    code: str
    title: str
    owner: Owner
    retryable: bool
    steps: list[str] = field(default_factory=list)

    def data(self) -> dict:
        return {
            "code": self.code,
            "title": self.title,
            "owner": self.owner,
            "retryable": self.retryable,
            "steps": self.steps,
        }


def _rerun_step(revision: Revision, can_author: bool) -> str:
    if not can_author:
        return (
            "Ask a designer on this item to generate metadata and preview again once the cause "
            "is fixed."
        )
    if revision.lifecycle_state != "WORKING":
        return (
            "This revision is not a working revision, so create a new revision with the fixed "
            "content; it is processed when the content is checked in."
        )
    return "Run Generate metadata & preview on this revision again."


def _upload_step(revision: Revision) -> str:
    if revision.lifecycle_state != "WORKING":
        return "Create a new revision and check the fixed file(s) in to it."
    return "Check the fixed file(s) in to this revision as new content."


def _admin(steps: list[str], can_administer: bool) -> list[str]:
    if can_administer:
        return steps
    return ["Ask a Modelryx administrator to do the following:"] + [f"  {step}" for step in steps]


def processing_fix(
    *,
    code: str | None,
    message: str,
    stage: str,
    revision: Revision,
    files: list[str],
    can_author: bool,
    can_administer: bool,
) -> FixPlan:
    """Fix plan for one failed processing job."""
    if not code or code == "PROCESSING_ERROR":
        code = classify_processing_failure(RuntimeError(message)).code
    cad = cad_key(revision.cad_system)
    application = revision.cad_system or "CAD"
    names = _files_text(files)
    rerun = _rerun_step(revision, can_author)
    upload = _upload_step(revision)

    def repair() -> list[str]:
        return [step.format(files=names) for step in _REPAIR.get(cad, _REPAIR_DEFAULT)]

    if code in {"INVALID_DOCUMENT", "INVALID_MODEL_STATE"}:
        title = (
            "The source file could not be read"
            if code == "INVALID_DOCUMENT"
            else "The model has failed features or recompute errors"
        )
        return FixPlan(code, title, "you", False, [*repair(), upload, rerun])
    if code == "MISSING_REFERENCE":
        steps = list(_REFERENCES.get(cad, _REFERENCES_DEFAULT))
        steps.append(
            "Check in the complete package (the assembly and every referenced file) as new "
            "content" + (" of a new revision." if revision.lifecycle_state != "WORKING" else ".")
        )
        return FixPlan(code, "Referenced files are missing", "you", False, [*steps, rerun])
    if code == "PROTECTED_DOCUMENT":
        return FixPlan(
            code,
            "The source file is password protected or encrypted",
            "you",
            False,
            [
                f"Open {names} in {application} and remove the password or encryption "
                "(save an unprotected copy).",
                upload,
                rerun,
            ],
        )
    if code == "MODEL_STATE_UNAVAILABLE":
        return FixPlan(
            code,
            "The requested model state does not exist in the source",
            "you",
            False,
            [
                f"Open {names} in {application} and check which model states (configurations) "
                "it contains.",
                "In Generate metadata & preview, pick one of those model states.",
                rerun,
            ],
        )
    if code == "UNSUPPORTED_CAD_FEATURE":
        return FixPlan(
            code,
            "The source uses something the worker cannot open",
            "you",
            False,
            [
                f"Check whether {names} needs an add-in or module the CAD worker does not have; "
                "if so, ask an administrator to install it on the worker.",
                f"Otherwise save {names} without that content, or export a supported format "
                "such as STEP AP242.",
                upload,
                rerun,
            ],
        )
    if code in {"RESOURCE_LIMIT", "OUT_OF_MEMORY"}:
        steps = [
            f"Simplify {names}: suppress hidden or cosmetic detail (threads, knurls, small "
            "fillets), or use a simplified representation or model state for large assemblies.",
            upload,
            rerun,
        ]
        admin = _admin(
            [
                "Review the processing limits (triangle and node limits) and the worker's memory; "
                "raise them if this model is expected to be this large."
            ],
            can_administer,
        )
        title = (
            "The model exceeded a processing limit"
            if code == "RESOURCE_LIMIT"
            else "The worker ran out of memory"
        )
        return FixPlan(code, title, "you", code == "OUT_OF_MEMORY", [*steps, *admin])
    if code == "TIMEOUT":
        return FixPlan(
            code,
            "The CAD operation timed out",
            "you",
            True,
            [
                (
                    "Run Generate metadata & preview again; a busy worker often succeeds the "
                    "second time."
                    if can_author
                    else rerun
                ),
                f"If it times out again, simplify {names} (suppress detail, use a simplified "
                "representation) and check it in as new content.",
                *_admin(
                    ["Check the worker's conversion timeout and how busy the worker is."],
                    can_administer,
                ),
            ],
        )
    if code == "NATIVE_PROCESS_CRASH":
        return FixPlan(
            code,
            f"{application} crashed while processing the file",
            "you",
            True,
            [
                rerun,
                f"If it crashes again, open {names} in {application} yourself; if it also "
                "fails there, repair or rebuild the file.",
                *_admin(
                    ["Review the CAD worker's crash log and restart the worker if it is unstable."],
                    can_administer,
                ),
            ],
        )
    if code == "CANCELLED":
        return FixPlan(
            code,
            "Processing was cancelled",
            "you",
            False,
            [rerun if can_author else "Ask a designer to start processing again if needed."],
        )
    if code in {
        "WORKER_UNAVAILABLE",
        "WORKER_LEASE_EXPIRED",
        "WORKER_CONFIGURATION",
        "NATIVE_DEPENDENCY_MISSING",
        "SOURCE_ACCESS_DENIED",
    }:
        admin_steps = {
            "WORKER_UNAVAILABLE": [
                f"Check that the {application} worker is running and that its /ready check "
                "reports ready (Operations page).",
                f"Check that the {application} license is available on the worker machine.",
            ],
            "WORKER_LEASE_EXPIRED": [
                f"Check that the {application} worker stays connected and is not restarting "
                "(Operations page and the worker log).",
            ],
            "WORKER_CONFIGURATION": [
                "Check the worker's endpoint URL and its worker key in the server settings and "
                "on the worker machine; they must match.",
            ],
            "NATIVE_DEPENDENCY_MISSING": [
                "Install the missing native library on the worker and check it matches the "
                "supported CAD version.",
            ],
            "SOURCE_ACCESS_DENIED": [
                "Give the worker's service account read access to the source files and write "
                "access to its processing folder.",
            ],
        }[code]
        titles = {
            "WORKER_UNAVAILABLE": f"The {application} worker was not available",
            "WORKER_LEASE_EXPIRED": "The worker stopped responding during processing",
            "WORKER_CONFIGURATION": "The worker is not configured correctly",
            "NATIVE_DEPENDENCY_MISSING": "The worker is missing a native library",
            "SOURCE_ACCESS_DENIED": "The worker could not access the files",
        }
        retryable = code in {"WORKER_UNAVAILABLE", "WORKER_LEASE_EXPIRED"}
        return FixPlan(
            code,
            titles[code],
            "administrator",
            retryable,
            [
                *_admin(admin_steps, can_administer),
                "Nothing in the file needs to change. " + rerun,
            ],
        )
    stage_hint = {
        "VALIDATING": "Open the generated output's source and repair the geometry the error names.",
        "CONVERTING": f"Check that {names} opens cleanly in {application}.",
        "PUBLISHING": "Retry; if the storage error repeats, ask an administrator to check the "
        "storage service.",
    }.get(stage.upper())
    steps = [stage_hint] if stage_hint else []
    if stage.upper() != "PUBLISHING":
        steps.extend(repair())
        steps.append(upload)
    steps.append(rerun)
    return FixPlan(
        code or "PROCESSING_ERROR",
        "Processing failed with an error that has no specific fix recorded",
        "you",
        False,
        steps,
    )


_FINDING_STEPS: dict[str, tuple[str, list[str]]] = {
    "GEOMETRY_ZERO_VOLUME": (
        "open_in_cad",
        ["Check that the model contains a closed solid body, not only surfaces or sketches."],
    ),
    "GEOMETRY_BBOX_INVALID": (
        "open_in_cad",
        ["Check that the model has visible bodies and that no body is suppressed or empty."],
    ),
    "GEOMETRY_INVALID": (
        "open_in_cad",
        ["Repair invalid or self-intersecting bodies so the solid is closed and consistent."],
    ),
    "BODY_GEOMETRY_UNAVAILABLE": (
        "open_in_cad",
        [
            "Check that the file contains surface or solid bodies; a drawing or a file with only "
            "sketches has none, and this warning can then be ignored."
        ],
    ),
    "ARRAY_GEOMETRY_UNVERIFIED": (
        "open_in_cad",
        [
            "Check the patterns or arrays in the model; their instances could not be verified, "
            "so feature counts may be incomplete."
        ],
    ),
    "METADATA_QUALITY_INCOMPLETE": (
        "review",
        [
            "Check which domains are partial (shown below) and whether the worker supports them "
            "for this file type; partial data limits search and similarity answers."
        ],
    ),
    "WORKER_REPORTED_WARNING": (
        "open_in_cad",
        ["Read the worker's warning (shown below) and fix the model if it applies."],
    ),
}


def finding_fix(finding: FindingInput, revision: Revision, can_author: bool) -> FixPlan:
    """Fix plan for one metadata issue found by the validation rules."""
    action, steps = _FINDING_STEPS.get(finding.code, ("review", ["Review the issue."]))
    cad = cad_key(revision.cad_system)
    plan = list(steps)
    if action == "open_in_cad":
        plan = [
            _REPAIR.get(cad, _REPAIR_DEFAULT)[0].format(files="the source file"),
            *plan,
        ]
    if action != "review":
        plan.append(_upload_step(revision))
        plan.append(_rerun_step(revision, can_author))
    return FixPlan(finding.code, finding.title, "you", False, plan)


def revision_quality_issues(db: Session, revision: Revision) -> list[FindingInput]:
    """Validation-rule findings on the revision's current, up-to-date metadata extraction."""
    extraction = (
        db.get(MetadataExtraction, revision.current_metadata_extraction_id)
        if revision.current_metadata_extraction_id
        else None
    )
    if extraction is None or extraction.status not in {"READY", "PARTIAL"}:
        return []
    if extraction.snapshot_id is not None and extraction.snapshot_id != latest_content_snapshot_id(
        db, revision.id
    ):
        return []
    metadata = extraction.metadata_json or {}
    findings: list[FindingInput] = []
    # Only judge what the worker recorded: no geometry block means no geometry to check.
    if isinstance((metadata.get("geometry") or {}).get("bounding_box"), dict):
        findings.extend(geometry_findings(metadata))
    if isinstance(metadata.get("quality"), dict):
        findings.extend(metadata_quality_findings(metadata))
    seen: set[tuple[str, str]] = set()
    issues = []
    for finding in findings:
        key = (finding.code, finding.message)
        # INFO findings (such as no mass on a drawing) are not problems to fix.
        if key in seen or finding.severity == "INFO":
            continue
        seen.add(key)
        issues.append(finding)
    order = {"CRITICAL": 0, "ERROR": 1, "WARNING": 2, "INFO": 3}
    issues.sort(key=lambda finding: (not finding.blocking, order.get(finding.severity, 4)))
    return issues[:MAX_ISSUES]


def render_steps(plan: FixPlan) -> list[str]:
    lines = [f"{plan.title}. How to fix it:"]
    number = 0
    for step in plan.steps:
        if step.startswith("  "):
            lines.append(f"   - {step.strip()}")
        else:
            number += 1
            lines.append(f"{number}. {step}")
    return lines
