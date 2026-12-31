import base64
import copy
import json
import stat
import zipfile
from types import SimpleNamespace

import pytest
from modelryx.services import external_workers
from modelryx.services.worker_output_bundles import validate_worker_bundle
from modelryx.services.worker_output_policy import allowed_worker_outputs, preferred_worker_outputs


def capabilities(system="Example CAD"):
    return {
        "contractVersion": "1.0",
        "cadSystem": system,
        "documentKinds": ["part", "assembly", "drawing"],
        "sourceExtensions": [".part", ".assembly", ".drawing"],
        "outputRoles": [
            "native-snapshot",
            "part-metadata",
            "model-preview",
            "glb",
            "drawing-pdf",
            "component-geometry",
        ],
        "processingProfile": {
            "preferredOutputs": {
                "part": ["glb"],
                "assembly": ["glb", "component-geometry"],
                "drawing": ["drawing-pdf"],
            },
            "outputContracts": {"component-geometry": "component-geometry-step-v1"},
            "includeRelatedDrawings": True,
        },
    }


@pytest.mark.parametrize("worker_id", ["solidworks", "engineering-west", "cad-17"])
@pytest.mark.parametrize("system", ["solidworks", "Example CAD", "Other Vendor"])
def test_registration_id_and_cad_system_do_not_select_output_policy(monkeypatch, worker_id, system):
    caps = external_workers.validate_capabilities(capabilities(system))
    worker = {"id": worker_id, "enabled": True, "capabilities": caps}
    monkeypatch.setattr(external_workers, "discover_workers", lambda *_: [worker])
    matched = external_workers.matching_worker(object(), "root.assembly", system, object())
    assert matched["id"] == worker_id
    profile = matched["capabilities"]["processingProfile"]
    assert preferred_worker_outputs("assembly", True, caps["outputRoles"], profile) == [
        "glb",
        "component-geometry",
    ]
    assert preferred_worker_outputs("drawing", False, caps["outputRoles"], profile) == [
        "drawing-pdf"
    ]


def test_annotations_are_asked_for_when_a_worker_offers_them() -> None:
    value = capabilities()
    value["outputRoles"].append("pmi")
    caps = external_workers.validate_capabilities(value)
    profile = caps["processingProfile"]
    preferred = profile["preferredOutputs"]["part"]
    assert preferred_worker_outputs("part", False, caps["outputRoles"], profile) == ["glb", "pmi"]
    assert preferred_worker_outputs("assembly", False, caps["outputRoles"], profile) == [
        "glb",
        "component-geometry",
        "pmi",
    ]
    # Without a model there is nothing to show them on.
    assert preferred_worker_outputs("drawing", False, caps["outputRoles"], profile) == [
        "drawing-pdf"
    ]
    assert profile["preferredOutputs"]["part"] is preferred and preferred == ["glb"]
    assert "pmi" not in preferred_worker_outputs("part", False, ["glb"], profile)


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(preferredOutputs=[]),
        lambda p: p["preferredOutputs"].pop("drawing"),
        lambda p: p["preferredOutputs"].update(unknown=[]),
        lambda p: p["preferredOutputs"].update(part=["glb", "glb"]),
        lambda p: p["preferredOutputs"].update(part=["not-advertised"]),
        lambda p: p["preferredOutputs"].update(part=["native-snapshot"]),
        lambda p: p["outputContracts"].update({"component-geometry": "unknown-v99"}),
        lambda p: p["outputContracts"].update({"unknown": None}),
        lambda p: p.update(includeRelatedDrawings="true"),
        lambda p: p.update(includeRelatedDrawings=1),
    ],
)
def test_invalid_profiles_are_rejected(change):
    caps = capabilities()
    change(caps["processingProfile"])
    with pytest.raises(ValueError):
        external_workers.validate_capabilities(caps)


def test_legacy_workers_keep_their_existing_profile():
    caps = capabilities()
    del caps["processingProfile"]
    validated = external_workers.validate_capabilities(caps)
    assert "processingProfile" not in validated
    assert preferred_worker_outputs("assembly", True, caps["outputRoles"]) == ["glb"]


def test_profile_requests_drawing_bundle_only_when_related_drawings_are_available():
    caps = capabilities()
    caps["outputRoles"].append("drawing-representations")
    profile = caps["processingProfile"]
    profile["preferredOutputs"]["part"].append("drawing-representations")
    profile["outputContracts"]["drawing-representations"] = "related-drawing-v1"
    profile = external_workers.validate_capabilities(caps)["processingProfile"]

    assert preferred_worker_outputs("part", False, caps["outputRoles"], profile) == ["glb"]
    assert preferred_worker_outputs("part", True, caps["outputRoles"], profile) == [
        "glb",
        "drawing-representations",
    ]


@pytest.mark.parametrize("case", ["complete", "truncated", "missing-name", "oversized"])
def test_saved_view_bundle_contract(tmp_path, case):
    caps = capabilities()
    caps["outputRoles"].append("presentation-representations")
    caps["processingProfile"]["preferredOutputs"]["part"].append("presentation-representations")
    caps["processingProfile"]["outputContracts"]["presentation-representations"] = "saved-views-v1"
    profile = external_workers.validate_capabilities(caps)["processingProfile"]
    assert "presentation-representations" in preferred_worker_outputs(
        "part", False, caps["outputRoles"], profile
    )
    png = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwC"
        "AAAAC0lEQVR42mP8/x8AAusB9Wl2ZpAAAAAASUVORK5CYII="
    )
    view = {"file": "view.png", "viewName": "Front", "viewType": "saved"}
    if case == "truncated":
        png = png[:-12]
    if case == "missing-name":
        del view["viewName"]
    if case == "oversized":
        png = png[:16] + (8193).to_bytes(4, "big") + png[20:]
    path = tmp_path / "views.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({
                "views": [view],
                "failures": [],
                "discoveryComplete": True,
            }),
        )
        archive.writestr("view.png", png)
    if case != "complete":
        with pytest.raises(RuntimeError, match="PNG"):
            validate_worker_bundle(
                path, "presentation-representations", 10000, 10000, contract="saved-views-v1"
            )
    else:
        manifest = validate_worker_bundle(
            path, "presentation-representations", 10000, 10000, contract="saved-views-v1"
        )
        assert manifest["views"][0]["viewName"] == "Front"


@pytest.mark.parametrize("discovery_complete", [True, False])
def test_empty_saved_view_inventory_requires_completed_discovery(tmp_path, discovery_complete):
    path = tmp_path / "views.zip"
    manifest = {"views": [], "discoveryComplete": discovery_complete, "failures": []}
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))

    with pytest.raises(RuntimeError, match="empty"):
        validate_worker_bundle(
            path, "presentation-representations", 10000, 10000, contract="presentation-images-v1"
        )
    if discovery_complete:
        assert validate_worker_bundle(
            path, "presentation-representations", 10000, 10000, contract="saved-views-v1"
        ) == manifest
    else:
        with pytest.raises(RuntimeError, match="empty"):
            validate_worker_bundle(
                path, "presentation-representations", 10000, 10000, contract="saved-views-v1"
            )


def test_bundle_publication_requires_an_exact_supported_contract():
    settings = SimpleNamespace(
        max_preview_bom_bytes=10,
        max_preview_glb_bytes=20,
        max_pdf_preview_bytes=30,
        max_preview_package_bytes=40,
    )
    profile = capabilities()["processingProfile"]
    assert "component-geometry" not in allowed_worker_outputs(settings)
    assert allowed_worker_outputs(settings, profile)["component-geometry"] == (
        "application/zip",
        40,
    )
    assert "unknown" not in allowed_worker_outputs(settings, {"outputContracts": {"unknown": None}})
    bad = copy.deepcopy(profile)
    bad["outputContracts"]["component-geometry"] = "unknown-v99"
    assert "component-geometry" not in allowed_worker_outputs(settings, bad)


def bundle(tmp_path, *, mutate=None, payload=b"ISO-10303-21;\nEND-ISO-10303-21;", extra=None):
    manifest = {
        "geometryUnits": "millimeter",
        "components": [
            {
                "file": "part.step",
                "occurrenceId": "occ-1",
                "partId": "definition-1",
                "nodeType": "part",
                "transformUnits": "millimeter",
                "transform": [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1],
            }
        ],
    }
    if mutate:
        mutate(manifest)
    path = tmp_path / "components.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("part.step", payload)
        if extra:
            archive.writestr(*extra)
    return path


def test_generic_bundle_validation_preserves_content_guards(tmp_path):
    path = bundle(tmp_path)
    result = validate_worker_bundle(
        path, "component-geometry", 100000, 100000, contract="component-geometry-step-v1"
    )
    assert result["components"][0]["occurrenceId"] == "occ-1"
    with pytest.raises(RuntimeError, match="contract"):
        validate_worker_bundle(path, "component-geometry", 100000, 100000, contract="unknown-v99")
    with pytest.raises(RuntimeError, match="size"):
        validate_worker_bundle(
            path, "component-geometry", 1, 100000, contract="component-geometry-step-v1"
        )


def test_autocad_stl_bundle_requires_complete_binary_mesh(tmp_path):
    step_bundle = bundle(tmp_path)
    with zipfile.ZipFile(step_bundle) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    manifest["components"][0].update(file="part.stl", nodeType="body")
    path = tmp_path / "stl-components.zip"
    contract = "component-geometry-stl-v1"
    triangle = bytes(80) + (1).to_bytes(4, "little") + bytes(50)
    for payload in (triangle, triangle[:-1]):
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("part.stl", payload)
        if payload == triangle:
            assert validate_worker_bundle(
                path, "component-geometry", 100000, 100000, contract=contract
            ) == manifest
        else:
            with pytest.raises(RuntimeError, match="STL is incomplete"):
                validate_worker_bundle(
                    path, "component-geometry", 100000, 100000, contract=contract
                )


def test_inventor_presentation_bundle_requires_complete_png(tmp_path):
    path = tmp_path / "presentation.zip"
    image = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aP1sAAAAASUVORK5CYII="
    )
    manifest = {"views": [{"file": "view.png", "source": "assembly.ipn"}]}
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("view.png", image)
    assert validate_worker_bundle(
        path, "presentation-representations", 100000, 100000, contract="presentation-images-v1"
    ) == manifest


@pytest.mark.parametrize(
    "case", ["truncated", "duplicate", "transform", "traversal", "undeclared", "symlink"]
)
def test_generic_component_bundle_rejects_unsafe_content(tmp_path, case):
    kwargs = {}
    if case == "truncated":
        kwargs["payload"] = b"ISO-10303-21; truncated"
    elif case == "duplicate":
        kwargs["mutate"] = lambda m: m["components"].append(copy.deepcopy(m["components"][0]))
    elif case == "transform":
        kwargs["mutate"] = lambda m: m["components"][0]["transform"].__setitem__(15, 0)
    elif case in {"traversal", "undeclared"}:
        kwargs["extra"] = ("../escape" if case == "traversal" else "undeclared.step", b"data")
    else:
        link = zipfile.ZipInfo("link.step")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        kwargs["extra"] = (link, b"part.step")
    with pytest.raises(RuntimeError):
        validate_worker_bundle(
            bundle(tmp_path, **kwargs),
            "component-geometry",
            100000,
            100000,
            contract="component-geometry-step-v1",
        )


@pytest.mark.parametrize("case", ["none", "failed", "incomplete", "undeclared", "wrong-role"])
def test_empty_drawing_inventory_requires_completed_discovery(tmp_path, case):
    manifest = {"drawings": [], "discoveryComplete": case != "incomplete", "failures": []}
    if case == "failed":
        manifest["failures"] = [{"source": "broken.drawing", "error": "Native export failed"}]
    if case == "wrong-role":
        manifest["components"] = []
    path = tmp_path / "drawings.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        if case == "undeclared":
            archive.writestr("unexpected.pdf", b"%PDF-1.4\n%%EOF\n")
    role = "component-geometry" if case == "wrong-role" else "drawing-representations"
    contract = "component-geometry-step-v1" if case == "wrong-role" else "related-drawing-v1"
    if case in {"none", "failed"}:
        assert validate_worker_bundle(path, role, 100000, 100000, contract=contract) == manifest
    else:
        with pytest.raises(RuntimeError):
            validate_worker_bundle(path, role, 100000, 100000, contract=contract)


@pytest.mark.parametrize("invalid", [{"failures": "none"}, {"discoveryComplete": "false"}])
def test_drawing_inventory_rejects_invalid_coverage(tmp_path, invalid):
    manifest = {"drawings": [{"file": "one.pdf", "sheetCount": 1}], **invalid}
    path = tmp_path / "drawings.zip"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("one.pdf", b"%PDF-1.4\n%%EOF")
    with pytest.raises(RuntimeError, match="invalid drawing coverage"):
        validate_worker_bundle(
            path, "drawing-representations", 10000, 10000, contract="related-drawing-v1"
        )
