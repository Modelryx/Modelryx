"""Validation of PartMetadata v2 documents.

A field that the contract does not know is reported and removed, so that a newer worker keeps
working with an older server. Missing required fields and wrong types are errors.
"""

from __future__ import annotations

import copy
import json
import re
from functools import lru_cache
from importlib.resources import files
from typing import Any

from jsonschema import Draft202012Validator, FormatChecker

from modelryx.metadata.validator import MetadataSchemaError

SCHEMA_VERSION = "2.0"


@lru_cache(maxsize=1)
def part_metadata_v2_validator() -> Draft202012Validator:
    resource = files("modelryx.metadata.schemas").joinpath("part_metadata_v2.json")
    schema = json.loads(resource.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema, format_checker=FormatChecker())


def validate_part_metadata_v2(metadata: Any) -> dict[str, Any]:
    """Return a valid copy of the document, without unknown fields and with a warning for each."""
    result = copy.deepcopy(metadata)
    if isinstance(result, dict) and re.fullmatch(r"2\.\d+", str(result.get("schema_version"))):
        # A later 2.x only adds fields, and unknown fields are removed below.
        result["schema_version"] = SCHEMA_VERSION
    unknown: set[str] = set()
    errors = []
    for error in part_metadata_v2_validator().iter_errors(result):
        if error.validator != "additionalProperties" or not isinstance(error.instance, dict):
            errors.append(error)
            continue
        known = error.schema.get("properties", {})
        for name in [key for key in error.instance if key not in known]:
            del error.instance[name]
            path = [str(part) for part in error.absolute_path if not isinstance(part, int)]
            unknown.add(".".join([*path, name]))
    if errors:
        error = min(errors, key=lambda item: [str(part) for part in item.absolute_path])
        path = ".".join(str(part) for part in error.absolute_path) or "$"
        raise MetadataSchemaError(f"PartMetadata schema error at {path}: {error.message[:500]}")
    problems = _reference_problems(result)
    if problems:
        raise MetadataSchemaError("; ".join(problems[:5]))
    for name in sorted(unknown)[:100]:
        result["quality"]["warnings"].append(
            {
                "code": "UNKNOWN_FIELD",
                "section": name.split(".")[0][:100],
                "text": f"The metadata field {name[:200]} is not known here and was ignored.",
            }
        )
    return result


def _reference_problems(metadata: dict[str, Any]) -> list[str]:
    """IDs must be unique and point to something. A schema cannot check that."""
    problems = []
    assembly = metadata.get("assembly", {})
    definitions = [value["id"] for value in assembly.get("definitions", [])]
    components = [value["id"] for value in assembly.get("components", [])]
    for label, ids in (("definition", definitions), ("component", components)):
        if len(ids) != len(set(ids)):
            problems.append(f"assembly has the same {label} id twice")
    known_definitions, known_components = set(definitions), set(components)
    parents = {}
    for component in assembly.get("components", []):
        if component["definition_id"] not in known_definitions:
            problems.append(f"component {component['id']} has an unknown definition_id")
        parent = component.get("parent_id")
        if parent is not None and parent not in known_components:
            problems.append(f"component {component['id']} has an unknown parent_id")
        parents[component["id"]] = parent
    safe: set[str | None] = {None}
    for start in parents:
        path: list[str] = []
        seen: set[str] = set()
        current: str | None = start
        while current not in safe and current in parents:
            if current in seen:
                problems.append(f"component {start} is inside itself")
                break
            seen.add(current)
            path.append(current)
            current = parents[current]
        safe.update(path)
    return problems
