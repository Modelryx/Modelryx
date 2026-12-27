"""Edited documents keep the display settings of their source."""

from __future__ import annotations

from zipfile import ZipFile

import pytest
from display_data import carry_display_data
from fcstd_visibility import read_saved_visibility

GUI = (
    '<?xml version="1.0" encoding="utf-8"?><Document><ViewProviderData Count="2">'
    '<ViewProvider name="Pad"><Properties>'
    '<Property name="Visibility"><Bool value="true"/></Property>'
    '<Property name="ShapeAppearance"><MaterialList file="ShapeAppearance"/></Property>'
    '</Properties></ViewProvider>'
    '<ViewProvider name="Box"><Properties>'
    '<Property name="Visibility"><Bool value="false"/></Property>'
    '<Property name="LineColorArray"><ColorList file="LineColorArray"/></Property>'
    "</Properties></ViewProvider></ViewProviderData></Document>"
)


@pytest.fixture
def files(tmp_path):
    source, output = tmp_path / "source.FCStd", tmp_path / "output.FCStd"
    with ZipFile(source, "w") as archive:
        archive.writestr("Document.xml", "before")
        archive.writestr("Pad.Shape.brp", "old shape")
        archive.writestr("GuiDocument.xml", GUI)
        archive.writestr("thumbnails/Thumbnail.png", "old picture")
        archive.writestr("ShapeAppearance", b"colors")
        archive.writestr("LineColorArray", b"lines")
    with ZipFile(output, "w") as archive:
        archive.writestr("Document.xml", "after")
        archive.writestr("Pad.Shape.brp", "new shape")
    return source, output


def test_settings_and_their_files_are_copied_unchanged(files):
    assert carry_display_data(*files) is True
    with ZipFile(files[1]) as archive:
        assert archive.namelist() == [
            "Document.xml", "Pad.Shape.brp", "GuiDocument.xml", "ShapeAppearance", "LineColorArray",
        ]
        assert archive.read("Document.xml") == b"after"
        assert archive.read("Pad.Shape.brp") == b"new shape"
        assert archive.read("GuiDocument.xml").decode() == GUI
        assert archive.read("ShapeAppearance") == b"colors"


def test_replaced_object_is_hidden(files):
    carry_display_data(*files, hidden={"Pad"})
    assert read_saved_visibility(files[1]) == {"Pad": False, "Box": False}


def test_settings_of_a_removed_object_are_left_out(files):
    # An object that is made again gets new settings under its old name.
    carry_display_data(*files, removed={"Pad", "Box"}, created={"Pad": None})
    assert read_saved_visibility(files[1]) == {"Pad": True}
    with ZipFile(files[1]) as archive:
        assert b'Count="1"' in archive.read("GuiDocument.xml")
        assert "ShapeAppearance" not in archive.namelist()


def test_file_name_that_the_document_uses_is_renamed(files):
    with ZipFile(files[1], "a") as archive:
        archive.writestr("ShapeAppearance", b"document data")
    carry_display_data(*files)
    with ZipFile(files[1]) as archive:
        assert archive.read("ShapeAppearance") == b"document data"
        assert archive.read("ShapeAppearance.1") == b"colors"
        assert b'file="ShapeAppearance.1"' in archive.read("GuiDocument.xml")


@pytest.mark.parametrize("gui", [None, "<Document"])
def test_source_without_readable_settings_is_accepted(files, gui):
    source, output = files
    with ZipFile(source, "w") as archive:
        archive.writestr("Document.xml", "before")
        if gui:
            archive.writestr("GuiDocument.xml", gui)
    assert carry_display_data(source, output) is False
    with ZipFile(output) as archive:
        assert archive.namelist() == ["Document.xml", "Pad.Shape.brp"]


@pytest.mark.parametrize(("materials", "colored"), [(1, True), (6, False)])
def test_created_object_is_shown_in_the_color_of_the_body(files, materials, colored):
    source, output = files
    color = materials.to_bytes(4, "little") + bytes(8 * materials)
    with ZipFile(source, "w") as archive:
        archive.writestr("GuiDocument.xml", GUI)
        archive.writestr("ShapeAppearance", color)
        archive.writestr("LineColorArray", b"lines")
    carry_display_data(source, output, created={"Hole": "Pad", "Sketch": None})
    assert read_saved_visibility(output) == {
        "Pad": True, "Box": False, "Hole": True, "Sketch": True,
    }
    with ZipFile(output) as archive:
        gui = archive.read("GuiDocument.xml").decode()
        assert '<ViewProviderData Count="4">' in gui
        # One color fits any shape; the colors of six faces do not.
        assert ("ShapeAppearanceCreated0" in archive.namelist()) is colored
        if colored:
            assert archive.read("ShapeAppearanceCreated0") == color
            assert 'file="ShapeAppearanceCreated0"' in gui
