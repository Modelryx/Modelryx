import hashlib
import json
import re
from datetime import UTC, datetime
from datetime import date as calendar_date

from modelryx.cad.inspection import EDITABLE_PARAMETERS, edit_key
from modelryx.cad.models import (
    CADAttributeChangeRequest,
    CADDocumentInspection,
    CADFeatureCreateRequest,
    CADFilletCreateRequest,
    CADHoleCreateRequest,
    CADPadCreateRequest,
    CADParameterChangeRequest,
    CADPocketCreateRequest,
    CADSketchCreateRequest,
)
from modelryx.models import CADOperationPlan, CADSession, Item, User

POSITIVE_PARAMETERS = {
    "length_mm",
    "length",
    "depth_mm",
    "depth",
    "diameter_mm",
    "diameter",
    "radius_mm",
    "radius",
}


def _unique_feature(inspection: CADDocumentInspection, target_id: str):
    matches = [feature for feature in inspection.features if feature.id == target_id]
    if len(matches) != 1:
        raise ValueError("CAD parent does not resolve uniquely in the authoritative inspection")
    return matches[0]


def resolve_feature_creation(
    request: CADFeatureCreateRequest,
    inspection: CADDocumentInspection,
    feature_id: str,
) -> tuple[str, str, dict, dict, str]:
    if isinstance(request, CADSketchCreateRequest):
        parent = _unique_feature(inspection, request.body_id)
        if parent.type.upper() != "BODY" and parent.native_type != "PartDesign::Body":
            raise ValueError("Sketch parent must be an inspected PartDesign body")
        if request.geometry == "rectangle":
            if (
                request.width_mm is None
                or request.height_mm is None
                or request.radius_mm is not None
            ):
                raise ValueError("Rectangle sketches require only width_mm and height_mm")
        elif (
            request.radius_mm is None
            or request.width_mm is not None
            or request.height_mm is not None
        ):
            raise ValueError("Circle sketches require only radius_mm")
        values = request.model_dump(exclude={"operation", "body_id"}, exclude_none=True)
        return request.body_id, "sketch", {}, {"feature_id": feature_id, **values}, "SKETCH"
    if isinstance(request, CADPadCreateRequest | CADPocketCreateRequest):
        profile = _unique_feature(inspection, request.profile_id)
        if profile.type.upper() != "SKETCH" and profile.native_type != "Sketcher::SketchObject":
            raise ValueError("Pad and pocket profiles must be inspected sketches")
        dimension = (
            {"length_mm": request.length_mm}
            if isinstance(request, CADPadCreateRequest)
            else {"depth_mm": request.depth_mm}
        )
        return (
            request.profile_id,
            "profile",
            {},
            {"feature_id": feature_id, **dimension},
            profile.type,
        )
    if isinstance(request, CADHoleCreateRequest):
        parent = _unique_feature(inspection, request.body_id)
        if parent.type.upper() != "BODY" and parent.native_type != "PartDesign::Body":
            raise ValueError("Hole parent must be an inspected PartDesign body")
        values = request.model_dump(exclude={"operation", "body_id"})
        return request.body_id, "body", {}, {"feature_id": feature_id, **values}, "HOLE"
    if isinstance(request, CADFilletCreateRequest):
        base = _unique_feature(inspection, request.base_feature_id)
        invalid_edges = any(index < 1 for index in request.edge_indices)
        duplicate_edges = len(set(request.edge_indices)) != len(request.edge_indices)
        if invalid_edges or duplicate_edges:
            raise ValueError("Fillet edge indices must be unique one-based values")
        return (
            request.base_feature_id,
            "edges",
            {},
            {
                "feature_id": feature_id,
                "edge_indices": request.edge_indices,
                "radius_mm": request.radius_mm,
            },
            base.type,
        )
    raise ValueError("Unsupported controlled feature creation request")


def state_token(session: CADSession, inspection: CADDocumentInspection) -> str:
    payload = {
        "session_id": str(session.id),
        "source_sha256": session.source_sha256,
        "worker_id": session.worker_id,
        "lock_version": session.lock_version,
        "inspection": inspection.model_dump(mode="json"),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def _one_line(value: str | None) -> str:
    """Text for the title block. The worker refuses anything that is not one printable line."""
    text = "".join(char if char.isprintable() else " " for char in value or "")
    return " ".join(text.split())[:255]


def drawing_values(
    item: Item, material: str | None, user: User, date: calendar_date | None = None
) -> dict[str, str]:
    """What the title block says about the part.

    It has no revision: the designer chooses only after the review whether the result becomes a new
    version of this revision or a new one.
    """
    values = {
        "number": item.part_number,
        "title": item.name,
        "material": material,
        "created_by": user.display_name,
        "date": date.isoformat() if date else None,
    }
    return {key: text for key, value in values.items() if (text := _one_line(value))}


def _format(value, unit: str | None) -> str:
    if value is None:
        return "none"
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return f"{value} {unit}".strip() if unit else str(value)


def _quoted(value) -> str:
    return "(empty)" if value in (None, "") else f'"{value}"'


def resolve_attribute_change(
    request: CADAttributeChangeRequest, inspection: CADDocumentInspection
) -> tuple[str, str]:
    """The tag as the drawing spells it and its current text, after checking the change."""
    matches = [feature for feature in inspection.features if feature.id == request.target_id]
    if len(matches) != 1 or matches[0].type != "TITLE_BLOCK":
        raise ValueError("The drawing has no title block attributes to edit")
    attributes = [
        value
        for value in matches[0].parameters
        if value.name.casefold() == request.attribute.casefold()
    ]
    if len(attributes) != 1 or not attributes[0].editable:
        raise ValueError(f"The title block has no attribute named {request.attribute}")
    current = attributes[0].value if isinstance(attributes[0].value, str) else ""
    if current.strip() == request.text.strip():
        raise ValueError(f"Title block {attributes[0].name} already reads {_quoted(current)}")
    return attributes[0].name, current


def parameter_label(inspection: CADDocumentInspection, target_id: str, parameter: str) -> str:
    """ "Pad Length", "BaseSketch Width" or "Material" for a plan target."""
    if parameter == "material":
        return "Material"
    if parameter == "drawing":
        return "Drawing"
    features = [feature for feature in inspection.features if feature.id == target_id]
    if len(features) == 1 and features[0].type == "PARAMETERS":
        return f"Parameter {parameter}"
    if len(features) == 1 and features[0].type == "TITLE_BLOCK":
        return f"Title block {parameter}"
    if len(features) != 1:
        return f"{target_id} {parameter}"
    matches = [value for value in features[0].parameters if value.name == parameter]
    label = matches[0].label if len(matches) == 1 and matches[0].label else parameter
    return f"{features[0].name or target_id} {label}"


def describe_change(
    inspection: CADDocumentInspection,
    target_id: str,
    parameter: str | None,
    expected,
    new_value,
    unit: str | None,
) -> str:
    """One readable line for the plan preview, e.g. "Change Pad Length from 8 mm to 12 mm"."""
    if parameter == "drawing" and isinstance(new_value, dict):
        return f"Make a drawing of {new_value.get('number') or 'this part'}"
    if parameter == "material":
        return f"Change material from {_format(expected, None)} to {_format(new_value, None)}"
    features = [feature for feature in inspection.features if feature.id == target_id]
    if len(features) == 1 and features[0].type == "PARAMETERS":
        return (
            f"Change parameter {parameter} from {_format(expected, unit)}"
            f" to {_format(new_value, unit)}"
        )
    if len(features) == 1 and features[0].type == "TITLE_BLOCK":
        return f"Change title block {parameter} from {_quoted(expected)} to {_quoted(new_value)}"
    if len(features) == 1 and not isinstance(new_value, dict):
        matches = [value for value in features[0].parameters if value.name == parameter]
        label = matches[0].label if len(matches) == 1 and matches[0].label else parameter
        return (
            f"Change {features[0].name or target_id} {label} from {_format(expected, unit)}"
            f" to {_format(new_value, unit)}"
        )
    return f"Set {target_id}.{parameter} from {expected} to {new_value} {unit or ''}".strip()


def resolve_parameter_change(
    request: CADParameterChangeRequest,
    inspection: CADDocumentInspection,
) -> tuple[str, float, str | None, str]:
    matches = [feature for feature in inspection.features if feature.id == request.target_id]
    if len(matches) != 1:
        raise ValueError("CAD target does not resolve uniquely in the authoritative inspection")
    feature = matches[0]
    if feature.type == "PARAMETERS":
        parameters = [value for value in feature.parameters if value.name == request.parameter]
        if len(parameters) != 1:
            raise ValueError(f"The model has no parameter named {request.parameter}")
        if (
            not parameters[0].editable
            or isinstance(parameters[0].value, bool)
            or not isinstance(parameters[0].value, int | float)
        ):
            raise ValueError(
                f"Parameter {request.parameter} is set by a relation, a table or a reference"
                " dimension, so it cannot be changed here"
            )
        if request.unit and request.unit != parameters[0].unit:
            raise ValueError("Parameter unit does not match the native unit")
        expected = float(parameters[0].value)
        if abs(request.value - expected) <= 1e-12:
            raise ValueError("Requested parameter value is already current")
        return feature.type, expected, parameters[0].unit, "parameter.set_value"
    if feature.type.upper() == "SKETCH" and re.fullmatch(r"Constraints\[\d+\]", request.parameter):
        parameters = [value for value in feature.parameters if value.name == request.parameter]
        if (
            len(parameters) != 1
            or not parameters[0].editable
            or parameters[0].unit not in {"mm", "deg"}
            or isinstance(parameters[0].value, bool)
            or not isinstance(parameters[0].value, int | float)
        ):
            raise ValueError("Sketch constraint is unavailable or not editable")
        if request.unit and request.unit != parameters[0].unit:
            raise ValueError("Sketch constraint unit does not match the native unit")
        if (
            parameters[0].native_constraint_type in {"Radius", "Diameter", "Distance"}
            and request.value <= 0
        ):
            raise ValueError("Sketch constraint value must be greater than zero")
        expected = float(parameters[0].value)
        if abs(request.value - expected) <= 1e-12:
            raise ValueError("Requested parameter value is already current")
        return feature.type, expected, parameters[0].unit, "sketch.constraint.set_value"
    allowed = EDITABLE_PARAMETERS.get(edit_key(feature.type, feature.native_type), set())
    if request.parameter not in allowed:
        raise ValueError(f"Parameter {request.parameter} is not editable for {feature.type}")
    parameters = [value for value in feature.parameters if value.name == request.parameter]
    if len(parameters) == 1 and not parameters[0].editable:
        raise ValueError(
            f"Parameter {request.parameter} does not drive {feature.name or feature.id}"
            " (for example a pocket set to Through all)"
        )
    if (
        len(parameters) != 1
        or isinstance(parameters[0].value, bool)
        or not isinstance(parameters[0].value, int | float)
    ):
        raise ValueError("Current parameter value is unavailable or ambiguous")
    expected = float(parameters[0].value)
    if request.parameter in POSITIVE_PARAMETERS and request.value <= 0:
        raise ValueError("CAD dimensions must be greater than zero")
    if abs(request.value - expected) <= 1e-12:
        raise ValueError("Requested parameter value is already current")
    unit = request.unit or parameters[0].unit or ("deg" if "angle" in request.parameter else "mm")
    return feature.type, expected, unit, "feature.parameter.set_value"


def refresh_plan_state(
    plan: CADOperationPlan,
    session: CADSession,
    inspection: CADDocumentInspection,
) -> None:
    now = datetime.now(UTC)
    if plan.status != "PENDING":
        raise ValueError(f"CAD plan is {plan.status.lower()}")
    expires_at = plan.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= now:
        plan.status = "EXPIRED"
        plan.decided_at = now
        raise ValueError("CAD plan has expired")
    if session.status != "READY" or plan.state_token != state_token(session, inspection):
        plan.status = "STALE"
        plan.decided_at = now
        raise ValueError("CAD session state changed; create a new plan")
