"""Distinguish native package dependencies from managed assembly occurrences."""

import logging
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from modelryx.models import ArtifactFile

logger = logging.getLogger("modelryx.cad")


def package_files(db: Session, source: ArtifactFile) -> list[ArtifactFile]:
    """The other verified files that are stored in one package with ``source``."""
    if source.artifact_id is None:
        return []
    return list(
        db.scalars(
            select(ArtifactFile)
            .where(
                ArtifactFile.artifact_id == source.artifact_id,
                ArtifactFile.id != source.id,
                ArtifactFile.state == "VERIFIED",
            )
            .order_by(ArtifactFile.reference_name, ArtifactFile.id)
        )
    )


def linked_drawing_files(db: Session, drawing: ArtifactFile) -> list[ArtifactFile]:
    """The files stored in one package with a Solid Edge drawing: the models that it shows.

    Solid Edge cannot save a drawing safely without them. Other documents are edited on their
    own, and the workers refuse a package for them.
    """
    if Path(drawing.original_filename).suffix.casefold() != ".dft":
        return []
    return package_files(db, drawing)


def is_managed_bom_reference(reference: dict) -> bool:
    properties = reference.get("properties")
    return not isinstance(properties, dict) or properties.get("is_bom_occurrence") is not False


def configuration_graph_problem(report: dict) -> str | None:
    """Why the configuration graph of a report is not valid, for people, or None when it is."""
    try:
        validate_configuration_graph(report)
    except KeyError as exc:
        reason = f"The field {exc.args[0]} is missing"
    except ValueError as exc:
        reason = str(exc)
    except (AttributeError, TypeError) as exc:
        # The text of these is about Python, so it is only for the log.
        logger.warning("configuration_graph_unreadable error=%s", exc)
        reason = "A field has a value of the wrong type"
    else:
        return None
    logger.warning("configuration_graph_invalid reason=%s", reason)
    return f"Invalid assembly configuration graph: {reason}"


def validate_configuration_graph(report: dict) -> None:
    """Verify the managed graph of a structured configuration report before staging."""
    if (
        report.get("managed_bom_view") != "structured-configuration-v1"
        or report.get("managed_bom_supported") is not True
    ):
        return

    def path(value):
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Missing configuration document path")
        return value.casefold()

    root = path(report.get("root_logical_path"))
    files = {path(f["logical_path"]) for f in report["files"]}
    definitions = {}
    identities = set()
    for row in report["native_definitions"]:
        child = path(row["document_path"])
        if child == root or child not in files or child in definitions:
            raise ValueError("Each managed file must have one configuration identity")
        identity = row["definition_id"]
        if not isinstance(identity, str) or not identity or identity in identities:
            raise ValueError("Duplicate or missing native definition identity")
        identities.add(identity)
        definitions[child] = (row["configuration"], identity)

    # One parent document may be placed repeatedly. Its child slots belong to
    # the definition and should appear only once in the managed graph.
    parents = {}
    occurrences = set()
    slots = {}
    occupied = set()
    for ref in report["references"]:
        if not is_managed_bom_reference(ref):
            continue
        parent = path(ref["parent_logical_path"])
        child = path(ref["child_logical_path"])
        props = ref["properties"]
        if parent != root and parent not in definitions:
            raise ValueError("Undeclared configuration parent")
        if definitions.get(child) != (props["configuration"], props["native_definition_id"]):
            raise ValueError("Component configuration differs from its native definition")
        key = (parent, ref["occurrence_key"])
        if key in occurrences:
            raise ValueError("Duplicate component occurrence in a configuration parent")
        occurrences.add(key)
        parents.setdefault(child, set()).add(parent)
        if "native_component_id" in props:
            slot = props["native_component_id"]
            # Promoted branches can reuse a local slot under different intermediate owners.
            position = (parent, props.get("promoted_through"), slot)
            if type(slot) is not int or slot < 0 or position in occupied:
                raise ValueError("Invalid or repeated native component slot")
            occupied.add(position)
            slots.setdefault((parent, child), set()).add(slot)
    if root not in files or parents.keys() != definitions.keys():
        raise ValueError("Unreachable configuration definition")
    try:
        TopologicalSorter(parents).prepare()
    except CycleError as exc:
        raise ValueError("Cyclic configuration dependencies") from exc

    bindings = report.get("configuration_bindings")
    if bindings is not None:
        selections = {path(key): value for key, value in bindings.items()}
        for child, (configuration, _) in definitions.items():
            if selections.get(child) != configuration:
                raise ValueError("Saved configuration differs from the native definition")

    for mapping in report.get("configuration_mappings", []):
        parent = path(mapping.get("parent", root))
        child = path(mapping["destination"])
        if parents.get(child) != {parent} or definitions[child][0] != mapping["configuration"]:
            raise ValueError("Configuration mapping does not match its owning assembly")
        expected = report.get("configuration") if parent == root else definitions[parent][0]
        if mapping.get("parent_configuration", expected) != expected:
            raise ValueError("Mapped assembly configuration differs from its definition")
        claimed = mapping["slots"]
        if (
            not isinstance(claimed, list)
            or not claimed
            or any(type(slot) is not int or slot < 0 for slot in claimed)
            or len(set(claimed)) != len(claimed)
            or ((parent, child) in slots and slots[parent, child] != set(claimed))
        ):
            raise ValueError("Mapped component slots do not match the owning assembly")
