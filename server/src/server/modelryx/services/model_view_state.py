"""The saved state of the 3D preview, checked field by field.

It mirrors ``ModelViewState`` in ``front/src/viewer/viewState.ts``. Unknown fields are refused, so
a state that a newer frontend writes needs a new ``version`` here first.
"""

import json
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

MAX_STATE_BYTES = 256 * 1024


def storable_text(value: str) -> str:
    """PostgreSQL cannot store a NUL character or half of a surrogate pair."""
    if "\x00" in value:
        raise ValueError("Text must not contain a NUL character")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("Text is not valid Unicode") from None
    return value


StorableText = Annotated[str, AfterValidator(storable_text)]
PartId = Annotated[StorableText, Field(min_length=1, max_length=2_000)]
PartIds = Annotated[list[PartId], Field(max_length=2_000)]
# Meters for measured points, shares of the model for the camera. Both stay far below this.
Coordinate = Annotated[float, Field(ge=-1e7, le=1e7)]
Vector = Annotated[list[Coordinate], Field(min_length=3, max_length=3)]


class StrictState(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class CameraState(StrictState):
    direction: Vector
    target: Vector
    size: float = Field(gt=0, le=1e6)
    projection: Literal["perspective", "parallel"]
    # Usually y or z. A view of the CAD file can turn the model over.
    up: Literal["x", "-x", "y", "-y", "z", "-z"]
    # The upper side of the screen, if the model was turned so that it does not stand upright.
    top: Vector | None = None

    @model_validator(mode="after")
    def has_a_direction(self):
        if not any(abs(value) > 1e-6 for value in self.direction):
            raise ValueError("The camera needs a direction")
        if self.top is not None:
            x, y, z = self.direction
            a, b, c = self.top
            across = (y * c - z * b, z * a - x * c, x * b - y * a)
            if not any(abs(value) > 1e-6 for value in across):
                raise ValueError("The upper side of the screen must be across the direction")
        return self


class SectionState(StrictState):
    axis: Literal["x", "y", "z"]
    position: float = Field(ge=0, le=1)
    flipped: bool


class HiddenParts(StrictState):
    hidden: PartIds


class VisibleParts(StrictState):
    visible: PartIds


class DisplayState(StrictState):
    mode: Literal["shaded", "shaded-edges", "wireframe", "metal"]
    transparency: float = Field(ge=0, le=100)


class ArcState(StrictState):
    center: Vector
    normal: Vector
    sweep: float = Field(gt=0, le=6.2832)


class MeasurementState(StrictState):
    type: Literal["distance", "edge", "diameter", "angle", "point"]
    points: list[Vector] = Field(min_length=1, max_length=60)
    circle: ArcState | None = None
    length: float | None = Field(default=None, ge=0, le=1e7)

    @model_validator(mode="after")
    def has_the_points_it_needs(self):
        by_edge = self.type in {"edge", "diameter"}
        if not by_edge and (self.circle or self.length is not None):
            raise ValueError("Only a measured edge has an arc or a length")
        if self.circle and self.length is not None:
            raise ValueError("A measured edge has an arc or a length, not both")
        count = len(self.points)
        if by_edge and self.length is not None:
            valid = count >= 2
        elif by_edge:
            valid = count == (1 if self.circle else 2)
        else:
            valid = count == {"distance": 2, "angle": 3, "point": 1}[self.type]
        if not valid:
            raise ValueError(f"Wrong number of points for a {self.type} measurement")
        return self


class ModelViewStateV1(StrictState):
    version: Literal[1]
    camera: CameraState
    section: SectionState | None = None
    explosion: float = Field(ge=0, le=1)
    parts: HiddenParts | VisibleParts
    display: DisplayState
    # What the parts are colored by, not the colors: opening the view shows the data of that day.
    colorBy: Literal["material", "class", "standard", "release"] | None = None
    # Dimensions and tolerances on the model, without or with those that the CAD system hides.
    pmi: Literal["shown", "all"] | None = None
    # The view of the CAD file whose annotations these are, by its name (`pmi_views`).
    cadView: Annotated[StorableText, Field(min_length=1, max_length=255)] | None = None
    selected: PartIds
    measurements: list[MeasurementState] = Field(max_length=50)

    @model_validator(mode="after")
    def a_view_of_the_cad_file_shows_annotations(self):
        if self.cadView is not None and self.pmi is None:
            raise ValueError("A view of the CAD file needs dimensions and tolerances")
        return self

    @model_validator(mode="after")
    def bounded_size(self):
        size = len(json.dumps(self.stored(), ensure_ascii=False).encode("utf-8"))
        if size > MAX_STATE_BYTES:
            raise ValueError("The view is too large to save")
        return self

    def stored(self) -> dict:
        return self.model_dump(mode="json", exclude_none=True)
