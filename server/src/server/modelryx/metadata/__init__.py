"""CAD-neutral engineering metadata validation and ingestion."""

from modelryx.metadata.derived import build_derived_metadata
from modelryx.metadata.engineering_validator import EngineeringMetadataError
from modelryx.metadata.equivalence import EquivalenceDifference, compare_part_metadata
from modelryx.metadata.reading import accept_part_metadata, stored_part_metadata
from modelryx.metadata.service import MetadataService
from modelryx.metadata.validator import MetadataSchemaError

__all__ = [
    "EngineeringMetadataError",
    "EquivalenceDifference",
    "MetadataSchemaError",
    "MetadataService",
    "accept_part_metadata",
    "build_derived_metadata",
    "compare_part_metadata",
    "stored_part_metadata",
]
