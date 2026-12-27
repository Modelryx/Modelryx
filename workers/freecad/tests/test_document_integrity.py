"""Edits must not silently lose what this FreeCAD cannot load."""

from __future__ import annotations

from types import SimpleNamespace
from zipfile import ZipFile

import pytest
from document_integrity import (
    declared_content,
    release,
    require_completely_loaded,
    require_supported_release,
)

DOCUMENT = """<?xml version='1.0' encoding='utf-8'?>
<Document SchemaVersion="4" ProgramVersion="{version}" FileVersion="1">
  <Objects Count="3">
    <Object type="PartDesign::Body" name="Body" id="1"/>
    <Object type="Part::FeaturePython" name="Screw" id="2"/>
    <Object type="App::Link" name="Link" id="3"/>
  </Objects>
  <ObjectData Count="3">
    <Object name="Body"><Properties Count="0"/></Object>
    <Object name="Screw"><Properties Count="2">
      <Property name="Proxy" type="App::PropertyPythonObject">
        <Python value="e30=" encoded="yes" module="fasteners.screw" class="Screw"/>
      </Property>
      <Property name="Note" type="App::PropertyPythonObject">
        <Python value="bnVsbA==" encoded="yes"/>
      </Property>
    </Properties></Object>
    <Object name="Link"><Properties Count="1">
      <Property name="LinkedObject" type="App::PropertyXLink">
        <XLink file="..\\parts/Bolt M4.FCStd" stamp="" name="Body"/>
      </Property>
    </Properties></Object>
  </ObjectData>
</Document>"""


@pytest.fixture
def content(tmp_path):
    path = tmp_path / "Part.FCStd"
    with ZipFile(path, "w") as archive:
        archive.writestr("Document.xml", DOCUMENT.format(version="26.3R45000 (Git)"))
    return declared_content(path)


def document(**objects):
    named = {name: SimpleNamespace(Label=name, **values) for name, values in objects.items()}
    return SimpleNamespace(getObject=named.get)


def test_reads_types_add_ons_and_linked_files(content):
    assert content.types == {
        "Body": "PartDesign::Body", "Screw": "Part::FeaturePython", "Link": "App::Link",
    }
    assert content.proxies == {("Screw", "Proxy"): "fasteners.screw"}
    assert content.linked_files == {"Link": ["Bolt M4.FCStd"]}


@pytest.mark.parametrize("runtime", ["1.1.3", "26.2.9"])
def test_file_of_a_newer_release_is_refused(content, runtime):
    with pytest.raises(ValueError, match=r"saved with FreeCAD 26\.3, but this worker"):
        require_supported_release(content, runtime)


@pytest.mark.parametrize("runtime", ["26.3.0", "26.10.0", "27.1.0", "unknown"])
def test_same_and_older_releases_are_accepted(content, runtime):
    require_supported_release(content, runtime)


def test_release_without_patch_or_version():
    assert release("1.1R20260725 (Git shallow)") == (1, 1)
    assert release("0.21") == (0, 21)
    assert release(None) is None and release("Unknown") is None


def test_dropped_object_is_refused(content):
    with pytest.raises(ValueError, match=r"would remove them: Screw \(Part::FeaturePython\)"):
        require_completely_loaded(content, document(Body={}, Link={}))


def test_missing_add_on_is_refused_and_named(content):
    with pytest.raises(ValueError, match=r"fasteners \(used by Screw\)"):
        require_completely_loaded(content, document(Body={}, Screw={"Proxy": None}, Link={}))


def test_loaded_document_is_accepted(content):
    require_completely_loaded(
        content, document(Body={}, Screw={"Proxy": object(), "Note": None}, Link={})
    )


@pytest.mark.parametrize("payload", [b"no archive", None])
def test_damaged_document_is_explained(tmp_path, payload):
    path = tmp_path / "Broken.FCStd"
    if payload is None:
        with ZipFile(path, "w") as archive:
            archive.writestr("Other.xml", "")
    else:
        path.write_bytes(payload)
    with pytest.raises(ValueError, match="Broken.FCStd is not a FreeCAD document"):
        declared_content(path)
