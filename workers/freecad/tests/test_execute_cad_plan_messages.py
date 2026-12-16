"""Messages the FreeCAD edit script gives when an edit can't be applied."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def script(monkeypatch):
    for name in ("FreeCAD", "Part", "Sketcher"):
        monkeypatch.setitem(sys.modules, name, SimpleNamespace())
    spec = importlib.util.spec_from_file_location(
        "test_execute_cad_plan", ROOT / "converter" / "execute_cad_plan.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def document(*objects):
    by_name = {obj.Name: obj for obj in objects}
    return SimpleNamespace(getObject=by_name.get)


def test_broken_fillet_explains_the_edge_reference(script) -> None:
    doc = document(
        SimpleNamespace(Name="Fillet", Label="Edge round", TypeId="PartDesign::Fillet")
    )

    message = script.broken_features_message(
        doc, [{"object": "Fillet", "state": "Touched, Invalid"}]
    )

    assert message.startswith(
        "The change made these features fail to rebuild: Edge round (Touched, Invalid)"
    )
    assert "Fillets and chamfers point at specific edges" in message


def test_other_broken_features_are_listed_without_fillet_advice(script) -> None:
    objects = [
        SimpleNamespace(Name=f"Pocket{i}", Label=f"Pocket{i}", TypeId="PartDesign::Pocket")
        for i in range(7)
    ]
    errors = [{"object": obj.Name, "state": "Invalid"} for obj in objects]

    message = script.broken_features_message(document(*objects), errors)

    assert "Pocket0 (Invalid)" in message and "Pocket4 (Invalid)" in message
    assert "Pocket5" not in message and message.endswith("and 2 more")
    assert "Fillets" not in message
