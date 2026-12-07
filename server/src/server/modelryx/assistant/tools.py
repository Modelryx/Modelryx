"""Read-only domain tools; model arguments never carry a principal or SQL."""

import hashlib
import json
import uuid
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from modelryx.api.assemblies import WhereUsedScope, find_where_used
from modelryx.api.items import readable_item_revision
from modelryx.assistant.models import AssistantAction, AssistantContext, AssistantReference
from modelryx.core.auth import Principal
from modelryx.engineering_search.models import SearchRequest
from modelryx.engineering_search.service import execute_search
from modelryx.models import Item
from modelryx.services.ai import build_revision_documents
from modelryx.services.ai_tool_protocol import ToolDefinition
from modelryx.services.artifact_content import latest_content_snapshot_id


class RevisionArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    item_id: uuid.UUID
    revision_id: uuid.UUID


class WhereUsedArguments(RevisionArguments):
    scope: WhereUsedScope
    depth: int = Field(default=5, ge=1, le=5, strict=True)


@dataclass(frozen=True)
class WhereUsedCheck:
    arguments: WhereUsedArguments
    fingerprint: str

    def stored(self) -> dict:
        return {
            "arguments": self.arguments.model_dump(mode="json"),
            "fingerprint": self.fingerprint,
        }


def where_used_checks_available(db: Session, principal: Principal, stored: list[dict]) -> bool:
    registry = EngineeringToolRegistry(db, principal)
    try:
        db.expire_all()
        for check in stored:
            registry.verify_where_used(
                WhereUsedCheck(
                    WhereUsedArguments.model_validate(check["arguments"]), check["fingerprint"]
                )
            )
    except (HTTPException, SQLAlchemyError, ValidationError, KeyError, TypeError):
        return False
    return True


class ToolSearchRequest(SearchRequest):
    limit: int = Field(default=20, ge=1, le=20)
    offset: int = Field(default=0, ge=0, le=1000)

    # No nested model calls or unbounded facet collection in a tool handler.
    similarity: None = None
    include_facets: Literal[False] = False


class SearchArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: ToolSearchRequest


@dataclass
class EvidenceResult:
    data: dict
    summary: str
    references: list[AssistantReference] = field(default_factory=list)
    actions: list[AssistantAction] = field(default_factory=list)
    # A revision alone does not identify mutable working content.
    versions: list[tuple[uuid.UUID, uuid.UUID, uuid.UUID | None]] = field(default_factory=list)
    where_used_check: WhereUsedCheck | None = None


@dataclass(frozen=True)
class RegisteredTool:
    definition: ToolDefinition
    arguments: type[BaseModel]
    handler: Callable[[BaseModel], EvidenceResult]


class EngineeringToolRegistry:
    def __init__(self, db: Session, principal: Principal):
        self.db = db
        self.principal = principal
        self.tools = {
            "search_items": RegisteredTool(
                ToolDefinition(
                    "search_items",
                    "Search readable items/revisions using exact engineering filters. "
                    "Supply request.limit <=20, offset <=1000. "
                    "Similarity and facets are unsupported. "
                    "Disclose applied filters and partial pages.",
                    SearchArguments.model_json_schema(),
                ),
                SearchArguments,
                self.search_items,
            ),
            "get_item_revision": RegisteredTool(
                ToolDefinition(
                    "get_item_revision",
                    "Get recorded metadata for an explicit readable item and revision UUID. "
                    "Use workspace IDs or IDs returned by search; never invent an identifier.",
                    RevisionArguments.model_json_schema(),
                ),
                RevisionArguments,
                self.get_item_revision,
            ),
            "get_where_used": RegisteredTool(
                ToolDefinition(
                    "get_where_used",
                    "Find readable assemblies using an exact item and revision UUID from search "
                    "or workspace context. Specify scope: current for working assemblies or "
                    "released for released assemblies. Depth is 1–5 (default 5). "
                    "Disclose scope, depth, and incomplete coverage.",
                    WhereUsedArguments.model_json_schema(),
                ),
                WhereUsedArguments,
                self.get_where_used,
            ),
        }

    @property
    def definitions(self) -> list[ToolDefinition]:
        return [tool.definition for tool in self.tools.values()]

    def validate_context(self, context: AssistantContext) -> dict:
        # Resolve only authorized IDs before exposing browser context to a provider.
        resolved = {}
        for key in ("item", "assembly"):
            pointer = getattr(context, key)
            if pointer is None:
                continue
            item = self.db.get(Item, pointer.item_id)
            revision_id = pointer.revision_id or (item.current_revision_id if item else None)
            if revision_id is None:
                raise HTTPException(404, "Item revision not found")
            readable_item_revision(self.db, pointer.item_id, revision_id, self.principal)
            resolved[key] = {"item_id": str(pointer.item_id), "revision_id": str(revision_id)}
        return resolved

    @contextmanager
    def _statement_timeout(self, remaining: float):
        # SQL timeouts bound individual statements. The orchestrator also stops
        # starting work after its wall-clock deadline.
        with self.db.begin_nested():
            prior_timeout = self.db.scalar(text("SHOW statement_timeout"))
            self.db.execute(
                text("SELECT set_config('statement_timeout', :timeout, true)"),
                {
                    "timeout": f"{max(1, min(10000, int(remaining * 1000)))}ms",
                },
            )
            yield
            self.db.execute(
                text("SELECT set_config('statement_timeout', :timeout, true)"),
                {
                    "timeout": prior_timeout,
                },
            )

    def execute(self, name: str, arguments: BaseModel, remaining: float) -> EvidenceResult:
        with self._statement_timeout(remaining):
            return self.tools[name].handler(arguments)

    def verify(self, results: list[EvidenceResult], *, remaining: float = 10) -> None:
        # Expire the identity map to avoid using stale ACL/state from earlier calls.
        self.db.expire_all()
        for result in results:
            if result.where_used_check:
                self.verify_where_used(result.where_used_check, remaining=remaining)
            for item_id, revision_id, snapshot_id in result.versions:
                readable_item_revision(self.db, item_id, revision_id, self.principal)
                if latest_content_snapshot_id(self.db, revision_id) != snapshot_id:
                    raise HTTPException(409, "Engineering content changed; retry the question")

    def _reference(self, item, revision, kind="REVISION") -> AssistantReference:
        return AssistantReference(
            type=kind,
            item_id=item.id,
            revision_id=revision.id,
            item_number=item.part_number,
            revision_code=revision.revision_code,
            label=f"{item.part_number} revision {revision.revision_code}",
        )

    def get_item_revision(self, arguments: RevisionArguments) -> EvidenceResult:
        revision = readable_item_revision(
            self.db,
            arguments.item_id,
            arguments.revision_id,
            self.principal,
        )
        item = self.db.get(Item, arguments.item_id)
        snapshot = latest_content_snapshot_id(self.db, revision.id)
        content = build_revision_documents(item, revision)[0]["content"]
        summary = f"{item.part_number} revision {revision.revision_code}: {item.name}."
        return EvidenceResult(
            data={
                "item_id": str(item.id),
                "revision_id": str(revision.id),
                "content_snapshot_id": str(snapshot) if snapshot else None,
                "item_number": item.part_number,
                "revision_code": revision.revision_code,
                "metadata_excerpt": content[:8000],
                "truncated": len(content) > 8000,
            },
            summary=summary,
            references=[self._reference(item, revision)],
            actions=[
                AssistantAction(type="OPEN_REVISION", item_id=item.id, revision_id=revision.id)
            ],
            versions=[(item.id, revision.id, snapshot)],
        )

    def _where_used(self, arguments: WhereUsedArguments):
        revision = readable_item_revision(
            self.db, arguments.item_id, arguments.revision_id, self.principal
        )
        items, warnings = find_where_used(
            self.db, self.principal, [revision], arguments.depth, arguments.scope
        )
        rows = items[:12]
        data = {
            "item_id": str(arguments.item_id),
            "revision_id": str(revision.id),
            "item_number": self.db.get(Item, arguments.item_id).part_number,
            "revision_code": revision.revision_code,
            "scope": arguments.scope,
            "max_depth": arguments.depth,
            "assemblies": [
                {
                    "item_id": str(row.parent_part.id),
                    "revision_id": str(row.parent_revision.id),
                    "item_number": row.parent_part.part_number,
                    "revision_code": row.parent_revision.revision_code,
                    "direct": row.direct,
                    "min_depth": row.depth,
                    "occurrence_count": row.occurrence_count,
                    "total_quantity": row.total_quantity,
                }
                for row in rows
            ],
            "matched_assembly_revisions": len(items),
            "truncated": len(items) > len(rows)
            or any("traversal" in warning for warning in warnings),
            "warnings": warnings,
        }
        # Include the paths behind the aggregates in the fingerprint without exposing them
        # to the provider. Losing access to any intermediate revision invalidates the result.
        paths = [
            sorted(
                [[segment.model_dump(mode="json") for segment in path] for path in row.paths],
                key=lambda path: tuple(segment["occurrence_id"] for segment in path),
            )
            for row in rows
        ]
        fingerprint = hashlib.sha256(
            json.dumps([data, paths], sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return revision, rows, data, WhereUsedCheck(arguments, fingerprint)

    def verify_where_used(self, check: WhereUsedCheck, *, remaining: float = 10) -> None:
        with self._statement_timeout(remaining):
            _, _, _, current = self._where_used(check.arguments)
            if current != check:
                raise HTTPException(409, "Assembly usage changed; retry the question")

    def get_where_used(self, arguments: WhereUsedArguments) -> EvidenceResult:
        revision, rows, data, check = self._where_used(arguments)
        references = [self._reference(self.db.get(Item, arguments.item_id), revision)]
        references.extend(
            self._reference(row.parent_part, row.parent_revision, "ASSEMBLY") for row in rows
        )
        count = data["matched_assembly_revisions"]
        summary = (
            f"Where-used for {data['item_number']} revision {data['revision_code']} in "
            f"{arguments.scope} assemblies to depth {arguments.depth}. "
            f"The traversal found {count} readable assembly revision(s)."
        )
        if rows:
            summary += f" Showing {len(rows)}. " + "; ".join(
                f"{ref.label} ({'direct' if row.direct else 'indirect'})"
                for ref, row in zip(references[1:], rows, strict=True)
            )
        return EvidenceResult(
            data=data,
            summary=summary,
            references=references,
            actions=[
                AssistantAction(
                    type="OPEN_REVISION", item_id=ref.item_id, revision_id=ref.revision_id
                )
                for ref in references
            ],
            versions=[
                (ref.item_id, ref.revision_id, latest_content_snapshot_id(self.db, ref.revision_id))
                for ref in references
            ],
            where_used_check=check,
        )

    def search_items(self, arguments: SearchArguments) -> EvidenceResult:
        response = execute_search(self.db, self.principal, arguments.request)
        references, actions, versions, rows = [], [], [], []
        for row in response.results:
            # Recheck visibility before returning domain search candidates.
            if row.revision_id is None:
                continue
            revision = readable_item_revision(self.db, row.item_id, row.revision_id, self.principal)
            item = self.db.get(Item, row.item_id)
            snapshot = latest_content_snapshot_id(self.db, revision.id)
            references.append(self._reference(item, revision, "SEARCH_RESULT"))
            actions.append(
                AssistantAction(
                    type="OPEN_REVISION",
                    item_id=item.id,
                    revision_id=revision.id,
                )
            )
            versions.append((item.id, revision.id, snapshot))
            rows.append(
                {
                    "item_id": str(item.id),
                    "revision_id": str(revision.id),
                    "content_snapshot_id": str(snapshot) if snapshot else None,
                    "item_number": item.part_number,
                    "name": item.name[:500],
                    "revision_code": revision.revision_code,
                    "material": row.material,
                    "mass_kg": row.mass_kg,
                    "dimensions_mm": row.dimensions_mm,
                }
            )
        warnings = list(response.warnings)
        if response.coverage.excluded_unknown:
            warnings.append("Search omitted revisions with unknown values for a requested filter.")
        return EvidenceResult(
            data={
                "applied_request": response.interpretation.model_dump(mode="json"),
                "results": rows,
                "total": response.total,
                "returned": len(rows),
                "truncated": response.total > len(rows) or arguments.request.offset > 0,
                "warnings": warnings,
                "coverage": response.coverage.model_dump(mode="json"),
            },
            summary=f"Search found {response.total} matching revision(s); returned {len(rows)}. "
            + "; ".join(ref.label for ref in references),
            references=references,
            actions=actions,
            versions=versions,
        )
