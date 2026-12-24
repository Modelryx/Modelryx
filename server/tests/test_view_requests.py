"""Which sentences are requests for the 3D view, and what they ask."""

import uuid

import pytest
from modelryx.assistant.models import AssistantContext
from modelryx.assistant.service import classify_intent
from modelryx.assistant.view_requests import (
    ClashCheck,
    Section,
    ViewRequest,
    parse_view_request,
)
from modelryx.assistant.view_tool import SetViewArguments, as_arguments
from modelryx.services.viewer_parts import PartQuery


def _context(*, assembly=True) -> AssistantContext:
    pointer = {"item_id": str(uuid.uuid4()), "revision_id": str(uuid.uuid4())}
    return AssistantContext.model_validate(
        {"item": pointer, **({"assembly": pointer} if assembly else {})}
    )


def _names(*kinds: str) -> PartQuery:
    return PartQuery(kinds=tuple(tuple(kind.split()) for kind in kinds))


@pytest.mark.parametrize(
    "message, expected",
    [
        ("Look from the top", {"look_from": "top"}),
        ("Please show me the front view.", {"look_from": "front"}),
        ("look at it from below", {"look_from": "bottom"}),
        ("view from the left side", {"look_from": "left"}),
        ("isometric view", {"look_from": "iso"}),
        ("Fit all", {"fit": True}),
        ("fit the model to the window", {"fit": True}),
        ("Show everything", {"show_all": True}),
        ("show all parts again", {"show_all": True}),
        ("Cut along X", {"section": Section("x")}),
        ("cut the model across the z axis", {"section": Section("z")}),
        ("Cut it open", {"section": Section()}),
        ("cut through the middle", {"section": Section()}),
        ("show a section view", {"section": Section()}),
        ("Cut through the bearing", {"section": Section(None, _names("bearing"))}),
        ("cut through the shaft unit along y", {"section": Section("y", _names("shaft unit"))}),
        ("make a cut through the pin", {"section": Section(None, _names("pin"))}),
        (
            "Cut through the bearing and the pin along x",
            {"section": Section("x", _names("bearing", "pin"))},
        ),
        ("cut through this part", {"section": Section(None, PartQuery(selected=True))}),
        ("Remove the cut", {"section": "off"}),
        ("turn off the section view", {"section": "off"}),
        ("Explode it", {"explosion": 0.5}),
        ("show the exploded view", {"explosion": 0.5}),
        ("explode the assembly fully", {"explosion": 1.0}),
        ("explode by 30%", {"explosion": 0.3}),
        ("take it apart", {"explosion": 0.5}),
        ("Put it together", {"explosion": 0.0}),
        ("close the exploded view", {"explosion": 0.0}),
        ("Color by material", {"color_by": "material"}),
        ("colour the parts by class", {"color_by": "class"}),
        ("color by standard status", {"color_by": "standard"}),
        ("Can you color the model by release state?", {"color_by": "release"}),
        ("color by status", {"color_by": "release"}),
        ("Show the CAD colors", {"color_by": "cad"}),
        ("remove the colors", {"color_by": "cad"}),
        (
            "Explode it, color by material and look from the top",
            {"explosion": 0.5, "color_by": "material", "look_from": "top"},
        ),
        ("Hide the housing", {"parts": (("hide", _names("housing")),)}),
        ("hide these", {"parts": (("hide", PartQuery(selected=True)),)}),
        ("isolate the selected parts", {"parts": (("isolate", PartQuery(selected=True)),)}),
        ("unhide the pin", {"parts": (("show", _names("pin")),)}),
        ("show the pin again", {"parts": (("show", _names("pin")),)}),
        ("Show only the bolts", {"parts": (("isolate", _names("bolts")),)}),
        (
            "hide everything except the bolts and the pin",
            {"parts": (("isolate", _names("bolts", "pin")),)},
        ),
        (
            "Isolate the bolts and the pin and look from the top",
            {"parts": (("isolate", _names("bolts", "pin")),), "look_from": "top"},
        ),
        (
            "Highlight the lever, then hide the base",
            {"parts": (("select", _names("lever")), ("hide", _names("base")))},
        ),
        ("clear the selection", {"parts": (("select", PartQuery()),)}),
        (
            "Reset the view",
            {
                "parts": (("select", PartQuery()),),
                "show_all": True,
                "section": "off",
                "explosion": 0.0,
                "color_by": "cad",
                "look_from": "iso",
                "fit": True,
                "pmi": "off",
            },
        ),
    ],
)
def test_changes_of_the_view(message, expected) -> None:
    assert parse_view_request(message) == ViewRequest(**expected)


@pytest.mark.parametrize(
    "message, check",
    [
        ("Check for clashes", ClashCheck()),
        ("check the assembly for collisions", ClashCheck()),
        ("Are there any clashes in this assembly?", ClashCheck()),
        ("run a clash check", ClashCheck()),
        ("Interference check, please", ClashCheck()),
        ("Do any parts overlap?", ClashCheck()),
        ("Which parts collide with each other?", None),
        ("which parts overlap each other", ClashCheck()),
        ("does anything touch?", ClashCheck()),
        ("find overlapping parts", ClashCheck()),
        ("Does the bolt touch the cover?", ClashCheck(_names("bolt"), _names("cover"))),
        (
            "do the bolts or the nut overlap with the base",
            ClashCheck(_names("bolts", "nut"), _names("base")),
        ),
        ("Do the bolt and the cover overlap?", ClashCheck(_names("bolt"), _names("cover"))),
        (
            "Is there a clash between the lock nut and the cover?",
            ClashCheck(_names("lock nut"), _names("cover")),
        ),
        (
            "check whether the pin collides with the lever",
            ClashCheck(_names("pin"), _names("lever")),
        ),
        ("Do the bolts touch each other?", ClashCheck(_names("bolts"), _names("bolts"))),
        ("does the pin touch anything else", ClashCheck(_names("pin"))),
        ("Does anything touch the pin?", ClashCheck(_names("pin"))),
        ("what does the pin overlap?", ClashCheck(_names("pin"))),
        ("what overlaps the pin", ClashCheck(_names("pin"))),
        ("Check the bolts and nuts for clashes", ClashCheck(_names("bolts", "nuts"))),
        ("check these for clashes", ClashCheck(PartQuery(selected=True))),
        ("check the bolts for clashes with the base", ClashCheck(_names("bolts"), _names("base"))),
    ],
)
def test_clash_checks(message, check) -> None:
    request = parse_view_request(message)
    if check is None:
        assert request is None or request.clashes != ClashCheck()
        return
    assert request == ViewRequest(clashes=check)
    # What an AI model would have asked instead means the same.
    assert SetViewArguments.model_validate(as_arguments(request)).request() == request


def test_a_clash_check_with_other_changes() -> None:
    assert parse_view_request("Isolate the bolts, then check for clashes") == ViewRequest(
        parts=(("isolate", _names("bolts")),), clashes=ClashCheck()
    )


OBSOLETE = ("OBSOLETE", "STANDARD:OBSOLETE")


@pytest.mark.parametrize(
    "message, do, query",
    [
        (
            "Which parts are not released?",
            "select",
            PartQuery(states=("RELEASED",), negated=True),
        ),
        ("how many parts are released", "select", PartQuery(states=("RELEASED",))),
        ("Show the obsolete parts", "select", PartQuery(states=OBSOLETE)),
        ("are there any obsolete parts?", "select", PartQuery(states=OBSOLETE)),
        (
            "Which parts are superseded or obsolete?",
            "select",
            PartQuery(states=("SUPERSEDED", *OBSOLETE)),
        ),
        ("hide the released parts", "hide", PartQuery(states=("RELEASED",))),
        ("isolate everything in approval", "isolate", PartQuery(states=("IN_APPROVAL",))),
        (
            "highlight the unreleased bolts",
            "select",
            PartQuery(kinds=(("bolts",),), states=("RELEASED",), negated=True),
        ),
        ("Show the preferred parts", "select", PartQuery(states=("STANDARD:PREFERRED",))),
        (
            "which standard parts are approved?",
            "select",
            PartQuery(states=("STANDARD:APPROVED",)),
        ),
        (
            "highlight the approved standard parts",
            "select",
            PartQuery(states=("STANDARD:APPROVED",)),
        ),
        ("Show everything made of steel", "select", PartQuery(materials=("steel",))),
        (
            "Which parts are made of stainless steel?",
            "select",
            PartQuery(materials=("stainless steel",)),
        ),
        (
            "highlight bolts made of steel or brass",
            "select",
            PartQuery(kinds=(("bolts",),), materials=("steel", "brass")),
        ),
        ("which parts have no material?", "select", PartQuery(no_material=True)),
        ("isolate the parts without a class", "isolate", PartQuery(no_class=True)),
        ("Show what ECO-12AB affects", "select", PartQuery(change="ECO-12AB")),
        ("Which parts are in ECO-12AB?", "select", PartQuery(change="ECO-12AB")),
        ("what does ECO-12AB affect?", "select", PartQuery(change="ECO-12AB")),
        (
            "isolate the bolts affected by eco-12ab",
            "isolate",
            PartQuery(kinds=(("bolts",),), change="ECO-12AB"),
        ),
        ("Highlight modified components", "select", PartQuery(modified=True)),
    ],
)
def test_parts_with_conditions(message, do, query) -> None:
    assert parse_view_request(message) == ViewRequest(parts=((do, query),))


def test_a_state_in_a_name_is_a_name() -> None:
    assert parse_view_request("highlight the working cylinder").parts == (
        ("select", _names("working cylinder")),
    )


@pytest.mark.parametrize(
    "message, intent",
    [
        # What was answered before is answered in the same way.
        ("Show revision history", "REVISION_HISTORY"),
        ("Show the drawing notes", "DRAWING_QUESTION"),
        ("show section A-A on the drawing", "DRAWING_QUESTION"),
        ("What material is this?", "ITEM_METADATA"),
        ("What changed from the previous revision?", "COMPARE_REVISIONS"),
        ("Which components changed from the previous revision?", "COMPARE_REVISIONS"),
        ("What is affected if I change this revision?", "CHANGE_IMPACT"),
        ("highlight what is affected if I change this", "CHANGE_IMPACT"),
        ("Which released assemblies use this revision?", "WHERE_USED"),
        ("What components are in this assembly?", "BOM_QUERY"),
        ("How many holes are in this assembly?", "ITEM_METADATA"),
        ("Find aluminum parts heavier than 2 kg", "ENGINEERING_SEARCH"),
        ("Highlight all bearings", "VIEWER_HIGHLIGHT"),
        ("Show the bearings", "VIEWER_HIGHLIGHT"),
        ("Isolate all bearings", "VIEWER_ISOLATE"),
        ("Show only the bearings", "VIEWER_ISOLATE"),
        ("Highlight modified components", "VIEWER_MODIFIED_COMPONENTS"),
        ("Highlight modified components and look from the top", "VIEWER_CHANGE"),
        ("Which parts are not released?", "VIEWER_CHANGE"),
        ("Show what ECO-12 affects", "VIEWER_CHANGE"),
        ("Hide the bearings", "VIEWER_CHANGE"),
        ("Color by material", "VIEWER_CHANGE"),
        ("Check for clashes", "VIEWER_CHANGE"),
        ("Check this part", "REVISION_INSIGHTS"),
        ("Check the latest validation result", "VALIDATION_DIAGNOSIS"),
        ("Do any parts have holes?", "ITEM_METADATA"),
    ],
)
def test_other_questions_keep_their_answers(message, intent) -> None:
    assert classify_intent(message, _context()) == intent


def test_the_view_needs_an_open_item_and_conditions_an_assembly() -> None:
    assert classify_intent("Color by material", _context(assembly=False)) == "VIEWER_CHANGE"
    part = classify_intent(
        "Which parts are made of stainless steel?", _context(assembly=False)
    )
    assert part == "ITEM_METADATA"
    assert classify_intent("Which parts are made of stainless steel?") == "ITEM_METADATA"


@pytest.mark.parametrize(
    "message",
    [
        "Cut the costs",
        "Color the bolts by hand",
        "Which parts are heavier than 2 kg?",
        "Which parts are there?",
        "Look from the top and tell me the weight",
        "Zoom",
        "",
    ],
)
def test_what_is_not_fully_understood_is_no_request(message) -> None:
    assert parse_view_request(message) is None
