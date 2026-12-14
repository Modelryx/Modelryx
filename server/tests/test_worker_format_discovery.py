"""URL-only external CAD servers supply the same neutral format contract as registrations."""

from types import SimpleNamespace

import httpx
import pytest
from modelryx.api.worker_health import cad_system_catalog, external_formats
from modelryx.services import external_workers
from modelryx.services.cad_systems import cad_system_identity

CAPABILITIES = {
    "contractVersion": "1.0",
    "cadSystem": "freecad",
    "workerName": "Native CAD service",
    "workerVersion": "42",
    "sourceExtensions": [".FCStd", ".fcnext"],
    "documentKinds": ["part", "assembly"],
    "dependencyAnalysis": True,
    "outputRoles": ["native-snapshot", "part-metadata", "model-preview", "glb"],
}


@pytest.fixture
def discovery(monkeypatch):
    calls = []
    workers = []
    monkeypatch.setattr(external_workers, "registered_workers", lambda _db: workers)

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def get(self, url, **kwargs):
            calls.append((url, kwargs))
            return httpx.Response(200, json=CAPABILITIES, request=httpx.Request("GET", url))

    monkeypatch.setattr(external_workers.httpx, "Client", lambda **_kwargs: Client())
    settings = SimpleNamespace(
        freecad_worker_url="http://native:8090",
        internal_worker_key="private-worker-key",
    )
    db = SimpleNamespace(get=lambda *_args: None)
    return db, settings, calls, workers


def test_url_only_server_advertises_its_actual_formats_without_internal_defaults(discovery):
    db, settings, calls, _workers = discovery
    formats = external_formats(db, None, settings)
    assert formats == [
        {
            "id": "freecad",
            "cadSystem": "freecad",
            "cadSystemId": "freecad",
            "cadSystemLabel": "FreeCAD",
            "workerName": "Native CAD service",
            "workerVersion": "42",
            "sourceExtensions": [".fcnext", ".fcstd"],
            "documentKinds": ["assembly", "part"],
            "dependencyAnalysis": True,
        }
    ]
    assert calls == [
        (
            "http://native:8090/api/v1/capabilities",
            {
                "headers": {"X-Modelryx-Worker-Key": "private-worker-key"},
            },
        )
    ]
    assert "url" not in formats[0]


def test_registered_endpoint_is_not_duplicated(discovery):
    db, settings, calls, workers = discovery
    workers.append(
        {
            "id": "custom-id",
            "enabled": True,
            "url": settings.freecad_worker_url,
            "capabilities": external_workers.validate_capabilities(CAPABILITIES),
        }
    )
    assert [w["id"] for w in external_formats(db, None, settings)] == ["custom-id"]
    assert calls == []


def test_explicitly_disabled_environment_url_does_not_advertise_invented_extensions(discovery):
    db, settings, calls, _workers = discovery
    db.get = lambda *_args: SimpleNamespace(value="")
    assert external_formats(db, None, settings) == []
    assert calls == []


@pytest.mark.parametrize("mode", ["offline", "invalid"])
def test_unverifiable_server_does_not_restore_hardcoded_freecad_format(
    discovery, monkeypatch, mode
):
    db, settings, _calls, _workers = discovery

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

        def get(self, url, **_kwargs):
            if mode == "offline":
                raise httpx.ConnectError("unavailable")
            return httpx.Response(
                200, json={"cadSystem": "freecad"}, request=httpx.Request("GET", url)
            )

    monkeypatch.setattr(external_workers.httpx, "Client", lambda **_kwargs: Client())
    assert external_formats(db, None, settings) == []


def test_upload_and_processing_use_the_same_advertised_extension_catalog(discovery):
    db, settings, _calls, _workers = discovery
    worker = external_workers.matching_worker(db, "part.fcnext", "freecad", settings)
    assert worker["id"] == "freecad"
    assert worker["capabilities"]["workerVersion"] == "42"
    assert external_workers.matching_worker(db, "part.notadvertised", "freecad", settings) is None


def test_catalog_groups_aliases_and_preserves_each_workers_format_contract(discovery):
    db, settings, calls, workers = discovery
    settings.freecad_worker_url = None
    for worker_id, system, extension in (
        ("part-host", "Inventor", ".ipt"),
        ("assembly-host", "Autodesk Inventor Professional", ".iam"),
        ("custom-host", "Example CAD", ".example"),
    ):
        workers.append({
            "id": worker_id, "enabled": True, "url": f"http://{worker_id}",
            "capabilities": external_workers.validate_capabilities({
                **CAPABILITIES, "cadSystem": system, "sourceExtensions": [extension],
            }),
        })

    catalog = {entry["id"]: entry for entry in cad_system_catalog(db, None, settings)}
    assert catalog["inventor"]["label"] == "Autodesk Inventor"
    assert catalog["inventor"]["hasWorker"] is True
    assert catalog["examplecad"]["label"] == "Example CAD"
    assert catalog["freecad"]["hasWorker"] is False
    assert "url" not in catalog["inventor"]
    formats = {entry["id"]: entry for entry in external_formats(db, None, settings)}
    assert formats["part-host"]["cadSystemId"] == formats["assembly-host"]["cadSystemId"]
    assert formats["assembly-host"]["cadSystem"] == "Autodesk Inventor Professional"
    assert formats["assembly-host"]["sourceExtensions"] == [".iam"]
    assert formats["part-host"]["sourceExtensions"] == [".ipt"]
    assert external_workers.matching_worker(db, "fixture.ipt", "Inventor", settings)["id"] == (
        "part-host"
    )
    assert calls == []


def test_catalog_lists_additional_systems_without_advertising_unconfigured_formats(discovery):
    db, settings, calls, _workers = discovery
    settings.freecad_worker_url = None
    catalog = {entry["id"]: entry for entry in cad_system_catalog(db, None, settings)}
    for reported, identifier, label in (
        ("SolidWorks", "solidworks", "SOLIDWORKS"),
        ("CATIA V5", "catia", "CATIA"),
        ("Pro/ENGINEER", "creo", "PTC Creo"),
        ("Fusion 360", "fusion", "Autodesk Fusion"),
        ("PTC Onshape", "onshape", "Onshape"),
        ("Rhinoceros", "rhino", "Rhino"),
        ("Bricsys BricsCAD", "bricscad", "BricsCAD"),
        ("Dassault DraftSight", "draftsight", "DraftSight"),
        ("Revit MEP", "revit", "Autodesk Revit"),
        ("MicroStation", "microstation", "Bentley MicroStation"),
        ("Graphisoft ArchiCAD", "archicad", "Archicad"),
        ("Trimble Tekla Structures", "teklastructures", "Tekla Structures"),
    ):
        assert cad_system_identity(reported).id == identifier
        assert catalog[identifier]["label"] == label
        assert catalog[identifier]["hasWorker"] is False
    assert external_formats(db, None, settings) == []
    assert calls == []


def test_pool_matches_aliases_but_never_guesses_between_systems(monkeypatch):
    def registration(system, enabled=True):
        return {
            "enabled": enabled,
            "url": f"http://worker-{system.replace(' ', '-')}",
            "capabilities": {"cadSystem": system, "sourceExtensions": [".ipt"]},
        }

    workers = [
        registration("Inventor"),
        registration("Autodesk Inventor"),
        registration("Inventor Professional", False),
        registration("Other"),
    ]
    monkeypatch.setattr(external_workers, "discover_workers", lambda *_: workers)
    assert external_workers.matching_workers(None, "test.IPT", "inventor", object()) == workers[:2]
    with pytest.raises(external_workers.AmbiguousWorkerError):
        external_workers.matching_workers(None, "test.ipt", "Unknown", object())


def test_rotation_stays_balanced_with_one_unreachable_endpoint():
    workers = [{"url": host} for host in ("http://a", "http://b", "http://c")]
    choices = [
        next(w["url"] for w in external_workers.dispatch_order(workers) if w["url"] != "http://a")
        for _ in range(8)
    ]
    assert sorted(choices[:2]) == ["http://b", "http://c"]
    assert choices == choices[:2] * 4
