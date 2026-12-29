"""Short PartMetadata samples for tests that only need a few sections."""

from modelryx.metadata.upgrade import upgrade_part_metadata


def from_v1(sections: dict) -> dict:
    """What Modelryx keeps of these sections of a 1.0 document, which workers still send."""
    no_shape = {"volume_mm3": 0, "surface_area_mm2": 0}
    no_box = {"x_mm": 0, "y_mm": 0, "z_mm": 0}
    return upgrade_part_metadata(
        {
            "schema": "modelryx.part-metadata",
            "schema_version": "1.0",
            **sections,
            "source": {
                "system": "freecad",
                "worker": "test-worker",
                "worker_version": "1",
                "extracted_at": "2026-07-08T12:00:00Z",
                **sections.get("source", {}),
            },
            "identity": {"name": "Sample", "kind": "part", **sections.get("identity", {})},
            "geometry": {
                "bounding_box": no_box, "shape": no_shape, **(sections.get("geometry") or {})
            },
            "quality": {"geometry": "complete", "warnings": [], **sections.get("quality", {})},
        }
    )
