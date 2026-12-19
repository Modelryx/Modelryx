"""Present verified assembly usage by the exact revision that was searched."""

import time

from fastapi import HTTPException
from sqlalchemy.exc import SQLAlchemyError

from modelryx.api.assemblies import WhereUsedScope
from modelryx.assistant.models import (
    AssemblyImpactCoverage,
    AssemblyImpactMatch,
    AssemblyImpactRevision,
    AssemblyUsage,
    AssemblyUsageCheck,
)
from modelryx.assistant.tool_loop import ToolExecution, ToolRun
from modelryx.assistant.tools import EngineeringToolRegistry, SearchArguments, WhereUsedArguments
from modelryx.services.ai_capacity import REQUEST_SCOPE


def lookup_assembly_impact_by_part_number(
    registry: EngineeringToolRegistry, part_number: str, scope: WhereUsedScope, timeout: float
) -> ToolRun:
    """Use the same authorized evidence tools with the caller's exact identifier."""
    run = ToolRun(answer="")
    deadline = time.monotonic() + timeout
    request_scope = REQUEST_SCOPE.get()
    if request_scope:
        deadline = min(deadline, request_scope.deadline)

    def remaining() -> float:
        if request_scope and request_scope.cancelled.is_set():
            return 0
        return deadline - time.monotonic()

    def execute(name: str, arguments: SearchArguments | WhereUsedArguments):
        time_left = remaining()
        if time_left <= 0:
            run.warnings.append("The lookup reached its time limit. Results may be incomplete.")
            return None
        started = time.monotonic()
        try:
            result = registry.execute(name, arguments, time_left)
        except (HTTPException, SQLAlchemyError):
            summary = {"error": "tool_unavailable"}
            status = "FAILED"
            result = None
            run.warnings.append("Some engineering evidence was unavailable.")
        else:
            evidence_id = f"T{len(run.evidence) + 1}"
            status = "COMPLETED"
            summary = {
                "evidence_id": evidence_id,
                "references": [ref.model_dump(mode="json") for ref in result.references],
            }
            run.evidence.append((evidence_id, result))
            run.warnings.extend(result.data["warnings"])
            if result.data["truncated"]:
                run.warnings.append("Retrieved evidence is truncated. Results may be incomplete.")
            if result.where_used_check is not None:
                run.where_used_checks.append(result.where_used_check)
        run.executions.append(
            ToolExecution(
                name,
                arguments.model_dump(mode="json"),
                status,
                round((time.monotonic() - started) * 1000, 3),
                summary,
            )
        )
        return result

    search = execute(
        "search_items",
        SearchArguments(
            request={
                "filters": {"identifiers": [part_number]},
                "limit": 2,
            }
        ),
    )
    if search is None:
        return run
    if search.data["total"] > 1:
        run.warnings.append(
            "More than one item matches this part number. "
            "Open the intended revision to check its assembly usage."
        )
    elif search.versions:
        item_id, revision_id, _ = search.versions[0]
        execute(
            "get_where_used",
            WhereUsedArguments(
                item_id=item_id,
                revision_id=revision_id,
                scope=scope,
            ),
        )

    try:
        registry.verify([result for _, result in run.evidence], remaining=remaining())
    except (HTTPException, SQLAlchemyError):
        return ToolRun(answer="", warnings=["Engineering sources changed. Retry the lookup."])
    run.warnings = list(dict.fromkeys(run.warnings))
    return run


def group_assembly_impact(run: ToolRun) -> list[AssemblyImpactMatch]:
    matches = {}
    checks = {}
    for evidence_id, result in run.evidence:
        check = result.where_used_check
        if check is None:
            for ref in result.references:
                if ref.type == "SEARCH_RESULT" and ref.revision_id is not None:
                    matches.setdefault((ref.item_id, ref.revision_id), (ref, evidence_id))
            continue

        args = check.arguments
        key = (args.item_id, args.revision_id)
        previous = checks.get(key)
        if previous is not None and previous.depth >= args.depth:
            continue
        checks[key] = AssemblyUsageCheck(
            evidence_id=evidence_id,
            depth=args.depth,
            partial=bool(result.data["truncated"] or result.data["warnings"]),
            assembly_revision_count=result.data["matched_assembly_revisions"],
            assemblies=[AssemblyUsage.model_validate(row) for row in result.data["assemblies"]],
        )

    return [
        AssemblyImpactMatch(
            item_id=ref.item_id,
            revision_id=ref.revision_id,
            item_number=ref.item_number,
            revision_code=ref.revision_code,
            search_evidence_id=evidence_id,
            usage=checks.get(key),
        )
        for key, (ref, evidence_id) in matches.items()
    ]


# Assemblies named per part in the server-written assembly impact answer.
_LISTED_ASSEMBLIES = 10


def describe_assembly_impact(
    matches: list[AssemblyImpactMatch],
    scope: WhereUsedScope,
    *,
    unverified: bool,
) -> str:
    if unverified:
        return "The part search could not be verified."
    if not matches:
        return "The search returned no matching revisions."

    checked = sum(match.usage is not None for match in matches)
    lines = [f"Checked {checked} of {len(matches)} retrieved revisions in {scope} assemblies."]
    for match in matches:
        usage = match.usage
        if usage is None:
            continue
        count = usage.assembly_revision_count
        if count:
            outcome = f"{count} assembly revision{'s' if count != 1 else ''} found"
            listed = usage.assemblies[:_LISTED_ASSEMBLIES]
            if listed:
                # Name the assemblies: a count alone does not answer "where is it used".
                outcome += ": " + ", ".join(
                    f"{row.item_number} revision {row.revision_code} "
                    f"({'direct' if row.direct else 'indirect'})"
                    for row in listed
                )
                if count > len(listed):
                    outcome += f" and {count - len(listed)} more"
            if usage.partial:
                outcome += " with partial coverage"
        elif usage.partial:
            outcome = "no use verified within the available coverage"
        else:
            outcome = "no recorded use found"
        lines.append(
            f"{match.item_number}, revision {match.revision_code}: {outcome}. [{usage.evidence_id}]"
        )
    return "\n".join(lines)


def assembly_impact_coverage(run: ToolRun) -> AssemblyImpactCoverage:
    searches = [result for _, result in run.evidence if result.where_used_check is None]
    retrieved = {
        (item_id, revision_id) for result in searches for item_id, revision_id, _ in result.versions
    }
    checked = {
        (check.arguments.item_id, check.arguments.revision_id) for check in run.where_used_checks
    }
    status = "unverified"
    if searches:
        limited = any(
            result.data.get("truncated") or result.data.get("warnings")
            for _, result in run.evidence
        )
        status = "partial" if checked != retrieved or limited else "complete"
    return AssemblyImpactCoverage(
        retrieved_revisions=len(retrieved), checked_revisions=len(checked), status=status
    )


__all__ = [
    "AssemblyImpactCoverage",
    "AssemblyImpactMatch",
    "AssemblyImpactRevision",
    "AssemblyUsage",
    "AssemblyUsageCheck",
    "assembly_impact_coverage",
    "describe_assembly_impact",
    "group_assembly_impact",
    "lookup_assembly_impact_by_part_number",
]
