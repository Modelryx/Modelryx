"""Shape similarity (L2): parts whose recorded CAD geometry has a similar form.

This is separate from ``find_similar_parts``, which compares metadata *text* embeddings and
needs the AI index. Shape similarity compares a small, deterministic signature built from the
geometry measurements CAD workers already record for each revision:

- proportions: middle / longest and shortest / longest bounding-box edge (orientation-free);
- fill: solid volume / bounding-box volume;
- compactness: 36 * pi * V^2 / A^3 (1 for a sphere, small for thin or spiky parts);
- topology complexity: face count on a log scale;
- feature mix: hole, fillet, chamfer, pocket, thread, pattern, extrusion and revolution
  counts, only when feature extraction is complete for both parts.

All of these are scale-free, so a part and its scaled-up variant score as the same shape;
``similar_size`` additionally keeps only candidates whose longest edge is within 25%.
The signature summarizes measurements; it does not compare surfaces, and a high score is not
proof that two parts are interchangeable. No provider or index is needed.
"""

import math
import uuid
from dataclasses import dataclass, field

from sqlalchemy import and_, func, select
from sqlalchemy.orm import Session

from modelryx.core.access import readable_revision_condition
from modelryx.core.auth import Principal
from modelryx.metadata.array_quality import has_unverified_array_geometry
from modelryx.models import Item, MetadataExtraction, Revision
from modelryx.services.artifact_content import latest_content_snapshot_id

SHAPE_FEATURES = (
    "hole",
    "fillet",
    "chamfer",
    "pocket",
    "thread",
    "pattern",
    "extrusion",
    "revolution",
)
WEIGHTS = {
    "proportions": 0.35,
    "fill": 0.25,
    "compactness": 0.15,
    "complexity": 0.10,
    "features": 0.15,
}
MAX_CANDIDATES = 2000
PROPORTION_WINDOW = 0.2
SIZE_RATIO = 0.8
MIN_SCORE = 0.7
MAX_RESULTS = 20
_COMPLEXITY_SCALE = math.log1p(5000)


@dataclass(frozen=True)
class ShapeSignature:
    aspect_mid: float
    aspect_min: float
    fill: float
    compactness: float | None
    complexity: float | None
    features: dict[str, int] | None
    size_mm: float

    def data(self) -> dict:
        return {
            "proportions": [round(self.aspect_mid, 4), round(self.aspect_min, 4)],
            "fill_ratio": round(self.fill, 4),
            "compactness": None if self.compactness is None else round(self.compactness, 4),
            "complexity": None if self.complexity is None else round(self.complexity, 4),
            "features": self.features,
            "longest_edge_mm": round(self.size_mm, 3),
        }


def _features_complete(metadata: dict) -> bool:
    quality = metadata.get("quality", {}).get("features")
    section = metadata.get("extraction", {}).get("sections", {}).get("features", {})
    return quality == "complete" and section.get("status") in {None, "complete"}


def signature_for(
    extraction: MetadataExtraction | None, revision_id: uuid.UUID
) -> tuple[ShapeSignature | None, str | None]:
    """The revision's signature, or ``None`` and the reason it cannot be compared."""
    if extraction is None or extraction.revision_id != revision_id:
        return None, "no CAD metadata has been extracted for this revision"
    if extraction.status not in {"READY", "PARTIAL"}:
        return None, "its CAD metadata extraction did not succeed"
    metadata = extraction.metadata_json or {}
    if metadata.get("quality", {}).get("geometry") != "complete":
        return None, "its recorded geometry is incomplete"
    if has_unverified_array_geometry(metadata):
        return None, "its array geometry is unverified"
    longest, middle, shortest = (
        extraction.bbox_max_mm or 0.0,
        extraction.bbox_mid_mm or 0.0,
        extraction.bbox_min_mm or 0.0,
    )
    volume, area = extraction.volume_mm3 or 0.0, extraction.surface_area_mm2 or 0.0
    if longest <= 0 or middle <= 0 or volume <= 0:
        return None, "its recorded geometry has no solid volume"
    compactness = min(1.0, 36 * math.pi * volume**2 / area**3) if area > 0 else None
    complexity = (
        min(1.0, math.log1p(extraction.face_count) / _COMPLEXITY_SCALE)
        if extraction.face_count
        else None
    )
    features = None
    if _features_complete(metadata):
        counts = {name: getattr(extraction, f"{name}_count") for name in SHAPE_FEATURES}
        if all(count is not None for count in counts.values()):
            features = counts
    return (
        ShapeSignature(
            aspect_mid=middle / longest,
            aspect_min=shortest / longest,
            fill=min(1.0, volume / (longest * middle * max(shortest, 1e-9))),
            compactness=compactness,
            complexity=complexity,
            features=features,
            size_mm=longest,
        ),
        None,
    )


def _count_similarity(a: int, b: int) -> float:
    return 1.0 - abs(a - b) / max(a, b, 1)


def compare(a: ShapeSignature, b: ShapeSignature) -> tuple[float, dict[str, float]]:
    """Weighted shape score in [0, 1] over the components both signatures have."""
    parts = {
        "proportions": 1.0
        - (abs(a.aspect_mid - b.aspect_mid) + abs(a.aspect_min - b.aspect_min)) / 2,
        "fill": 1.0 - abs(a.fill - b.fill),
    }
    if a.compactness is not None and b.compactness is not None:
        parts["compactness"] = 1.0 - abs(a.compactness - b.compactness)
    if a.complexity is not None and b.complexity is not None:
        parts["complexity"] = 1.0 - abs(a.complexity - b.complexity)
    if a.features is not None and b.features is not None:
        parts["features"] = sum(
            _count_similarity(a.features[name], b.features[name]) for name in SHAPE_FEATURES
        ) / len(SHAPE_FEATURES)
    total = sum(WEIGHTS[name] for name in parts)
    score = sum(WEIGHTS[name] * value for name, value in parts.items()) / total
    return max(0.0, min(1.0, score)), {name: round(value, 4) for name, value in parts.items()}


@dataclass(frozen=True)
class ShapeMatch:
    item: Item
    revision: Revision
    score: float
    components: dict[str, float]
    size_ratio: float
    snapshot_id: uuid.UUID | None

    @property
    def label(self) -> str:
        return f"{self.item.part_number} — {self.item.name}, revision {self.revision.revision_code}"

    def data(self) -> dict:
        return {
            "item_id": str(self.item.id),
            "revision_id": str(self.revision.id),
            "item_number": self.item.part_number,
            "name": self.item.name[:200],
            "revision_code": self.revision.revision_code,
            "shape_score": round(self.score, 4),
            "components": self.components,
            "size_ratio": round(self.size_ratio, 3),
        }


@dataclass
class ShapeSearch:
    item: Item
    revision: Revision
    similar_size: bool
    signature: ShapeSignature | None = None
    unavailable_reason: str | None = None
    matches: list[ShapeMatch] = field(default_factory=list)
    candidates_checked: int = 0
    candidates_skipped: int = 0
    truncated: bool = False

    def data(self) -> dict:
        return {
            "item_id": str(self.item.id),
            "revision_id": str(self.revision.id),
            "item_number": self.item.part_number,
            "revision_code": self.revision.revision_code,
            "method": "recorded_geometry_signature",
            "similar_size": self.similar_size,
            "signature": self.signature.data() if self.signature else None,
            "unavailable_reason": self.unavailable_reason,
            "matches": [match.data() for match in self.matches],
            "min_score": MIN_SCORE,
            "candidates_checked": self.candidates_checked,
            "candidates_without_usable_geometry": self.candidates_skipped,
            "truncated": self.truncated,
        }


def find_similar_shapes(
    db: Session,
    principal: Principal,
    item: Item,
    revision: Revision,
    *,
    limit: int = 10,
    similar_size: bool = False,
) -> ShapeSearch:
    """Callers must already have authorized ``revision`` for ``principal``."""
    limit = max(1, min(limit, MAX_RESULTS))
    search = ShapeSearch(item=item, revision=revision, similar_size=similar_size)
    if item.part_type != "PART":
        search.unavailable_reason = "shape similarity compares parts, not assemblies"
        return search
    extraction = (
        db.get(MetadataExtraction, revision.current_metadata_extraction_id)
        if revision.current_metadata_extraction_id
        else None
    )
    search.signature, search.unavailable_reason = signature_for(extraction, revision.id)
    source = search.signature
    if source is None:
        return search

    mid_ratio = MetadataExtraction.bbox_mid_mm / MetadataExtraction.bbox_max_mm
    min_ratio = MetadataExtraction.bbox_min_mm / MetadataExtraction.bbox_max_mm
    conditions = [
        Item.id != item.id,
        Item.part_type == "PART",
        Item.status == "ACTIVE",
        MetadataExtraction.status.in_(["READY", "PARTIAL"]),
        MetadataExtraction.bbox_max_mm > 0,
        MetadataExtraction.volume_mm3 > 0,
        mid_ratio.between(
            source.aspect_mid - PROPORTION_WINDOW, source.aspect_mid + PROPORTION_WINDOW
        ),
        min_ratio.between(
            source.aspect_min - PROPORTION_WINDOW, source.aspect_min + PROPORTION_WINDOW
        ),
        readable_revision_condition(db, principal),
    ]
    if similar_size:
        conditions.append(
            MetadataExtraction.bbox_max_mm.between(
                source.size_mm * SIZE_RATIO, source.size_mm / SIZE_RATIO
            )
        )
    rows = db.execute(
        select(Item, Revision, MetadataExtraction)
        .join(Revision, Revision.id == Item.current_revision_id)
        .join(
            MetadataExtraction,
            and_(
                MetadataExtraction.id == Revision.current_metadata_extraction_id,
                MetadataExtraction.revision_id == Revision.id,
            ),
        )
        .where(*conditions)
        .order_by(
            func.abs(mid_ratio - source.aspect_mid) + func.abs(min_ratio - source.aspect_min),
            Item.part_number,
            Revision.id,
        )
        .limit(MAX_CANDIDATES + 1)
    ).all()
    if len(rows) > MAX_CANDIDATES:
        search.truncated = True
        rows = rows[:MAX_CANDIDATES]

    scored = []
    for candidate_item, candidate_revision, candidate_extraction in rows:
        signature, _reason = signature_for(candidate_extraction, candidate_revision.id)
        if signature is None:
            search.candidates_skipped += 1
            continue
        search.candidates_checked += 1
        score, components = compare(source, signature)
        if score >= MIN_SCORE:
            size_ratio = signature.size_mm / source.size_mm
            scored.append(
                (score, candidate_item, candidate_revision, candidate_extraction, components,
                 size_ratio)
            )
    scored.sort(key=lambda row: (-row[0], row[1].part_number, row[2].id))
    for score, candidate_item, candidate_revision, candidate_extraction, components, ratio in (
        scored
    ):
        # Geometry measured for older content no longer describes the revision.
        snapshot = latest_content_snapshot_id(db, candidate_revision.id)
        measured = candidate_extraction.snapshot_id
        if measured is not None and snapshot != measured:
            search.candidates_skipped += 1
            continue
        search.matches.append(
            ShapeMatch(candidate_item, candidate_revision, score, components, ratio, snapshot)
        )
        if len(search.matches) >= limit:
            search.truncated |= len(scored) > limit
            break
    return search


def render_shape_search(search: ShapeSearch) -> str:
    head = f"{search.item.part_number} revision {search.revision.revision_code}"
    if search.signature is None:
        return (
            f"I can't compare the shape of {head}: {search.unavailable_reason}. "
            "Shape similarity uses the geometry measurements recorded when the CAD file is "
            "processed. Try \"Find similar parts\" to compare recorded metadata instead."
        )
    size = " of a similar size (longest edge within 25%)" if search.similar_size else ""
    if not search.matches:
        return (
            f"No readable parts{size} have a shape close to {head} "
            f"(shape score of at least {MIN_SCORE:.2f}; {search.candidates_checked} "
            "candidate(s) compared)."
        )
    lines = [
        f"Parts{size} with a shape similar to {head}, ranked by shape score "
        "(proportions, fill, compactness, face count and feature mix; size is ignored "
        "unless you ask for a similar size):"
    ]
    for match in search.matches:
        lines.append(
            f"- {match.label} (shape score {match.score:.2f}, "
            f"{match.size_ratio:.2f}× the size)"
        )
    if search.truncated:
        lines.append("More parts passed the threshold than are shown.")
    lines.append(
        "Scores compare recorded geometry measurements, not the surfaces themselves; a high "
        "score does not mean the parts are interchangeable."
    )
    return "\n".join(lines)
