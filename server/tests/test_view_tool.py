"""An AI model changes the 3D view through ``set_3d_view``. The model here is scripted."""

import io
import json
import urllib.error
import uuid

import pytest
from auth_helpers import AUTH
from fastapi.testclient import TestClient
from modelryx.api.main import app
from modelryx.assistant.models import AssistantViewerAction
from modelryx.assistant.tools import EngineeringToolRegistry
from modelryx.assistant.view_requests import parse_view_request
from modelryx.assistant.view_tool import SetViewArguments, as_arguments
from modelryx.assistant.viewer_answers import merge_views
from modelryx.core.auth import Principal
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.services.ai_evaluation import ProviderSpec, provider_settings
from pydantic import ValidationError
from test_part_data import Assembly
from test_viewer_parts import _step, _view

client = TestClient(app)
VIEW = {"open": True}


@pytest.fixture(scope="module")
def assembly():
    return Assembly()


class Model:
    """Follows a script: tool calls, then a text. Keeps what it was sent."""

    def __init__(self, *script):
        self.script = list(script)
        self.requests = []

    def open(self, request, timeout):
        payload = json.loads(request.data)
        prompt = json.loads(payload["messages"][0]["content"])
        if "claims" in prompt:
            verdicts = [
                {"claim": claim["id"], "verdict": "supported", "reason": ""}
                for claim in prompt["claims"]
            ]
            return self._reply(self._call(payload["tools"][0]["name"], {"verdicts": verdicts}))
        self.requests.append(payload)
        if not self.script:
            raise urllib.error.HTTPError(request.full_url, 400, "Bad Request", {}, io.BytesIO())
        turn = self.script.pop(0)
        if isinstance(turn, str):
            return self._reply({"type": "text", "text": turn}, reason="end_turn")
        return self._reply(*(self._call(name, arguments) for name, arguments in turn))

    @staticmethod
    def _call(name, arguments):
        return {"type": "tool_use", "id": uuid.uuid4().hex, "name": name, "input": arguments}

    @staticmethod
    def _reply(*content, reason="tool_use"):
        body = {
            "usage": {"input_tokens": 1, "output_tokens": 1},
            "stop_reason": reason,
            "content": list(content),
        }
        return io.BytesIO(json.dumps(body).encode())

    @property
    def prompt(self):
        return json.loads(self.requests[0]["messages"][0]["content"])

    @property
    def tools(self):
        return {tool["name"] for tool in self.requests[0]["tools"]}

    def results(self, request=-1):
        return [
            json.loads(block["content"])
            for message in self.requests[request]["messages"][1:]
            if message["role"] == "user"
            for block in message["content"]
        ]


@pytest.fixture
def script(monkeypatch):
    settings = provider_settings(
        get_settings(),
        ProviderSpec("anthropic", "claude-sonnet-5-5"),
        api_key="test-key",
        ai_tool_calling_enabled=True,
        ai_knowledge_grounding_enabled=False,
    )
    monkeypatch.setitem(app.dependency_overrides, get_settings, lambda: settings)

    def use(*turns):
        model = Model(*turns)
        monkeypatch.setattr("modelryx.services.ai_adapters._PROVIDER_OPENER.open", model.open)
        return model

    return use


def _ask(assembly, message, *, view=VIEW, conversation=None):
    pointer = {"item_id": str(assembly.box_item), "revision_id": str(assembly.box)}
    response = client.post(
        "/api/v1/ai/assistant/messages",
        headers=AUTH,
        json={
            "message": message,
            "conversation_id": conversation,
            "context": {
                "item": pointer,
                "assembly": pointer,
                **({"view": view} if view is not None else {}),
            },
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _bolts(do="select"):
    return {"parts": [{"do": do, "parts": {"names": ["bolt"]}}]}


# ---------------------------------------------------------------------- arguments


@pytest.mark.parametrize(
    "message",
    [
        "Isolate the bolts and the lock nuts and look from the top",
        "Which parts are not released?",
        "highlight the approved standard parts",
        "Show the obsolete parts",
        "hide parts made of steel without a class",
        "Show what ECO-12AB affects",
        "Highlight modified components",
        "Cut through the bearing along x, explode it by 30% and color by material",
        "Remove the cut and show the CAD colors",
        "hide these",
        "Reset the view",
    ],
)
def test_a_phrase_and_the_tool_mean_the_same(message) -> None:
    request = parse_view_request(message)
    arguments = as_arguments(request)
    json.dumps(arguments)
    assert SetViewArguments.model_validate(arguments).request() == request


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"parts": [{"do": "hide", "parts": {}}]},
        {"parts": [{"do": "hide", "parts": {"names": ["the parts"]}}]},
        {"parts": [{"do": "hide", "parts": {"selected": True, "names": ["bolt"]}}]},
        {"parts": [{"do": "delete", "parts": {"names": ["bolt"]}}]},
        {"parts": [{"do": "hide", "ids": ["p1"], "parts": {"names": ["bolt"]}}]},
        {"section": {}, "remove_section": True},
        {"section": {"position": 0.2, "move": {"toward": "left"}}},
        {"section": {"axis": "x", "move": {"toward": "left"}}},
        {"section": {"position": 1.2}},
        {"explosion": 2},
        {"look_from": "inside"},
        {"check_clashes": {"against": {"names": ["bolt"]}}},
    ],
)
def test_wrong_arguments_are_refused(arguments) -> None:
    with pytest.raises(ValidationError):
        SetViewArguments.model_validate(arguments)


def test_several_changes_become_one_step() -> None:
    def action(**changes):
        return AssistantViewerAction(snapshot_id=None, **changes)

    merged = merge_views(
        [
            action(parts=[_step(["a"], "hide")], explosion=0.5, look_from="top"),
            action(parts=[_step(["b"])], explosion=0, fit=True),
        ]
    )
    assert [step.ids for step in merged.parts] == [["a"], ["b"]]
    assert (merged.explosion, merged.look_from, merged.fit) == (0, "top", True)
    # Showing everything makes the earlier hiding pointless.
    merged = merge_views([action(parts=[_step(["a"], "hide")]), action(show_all=True)])
    assert merged.parts == [] and merged.show_all
    assert merge_views([]) is None


# ------------------------------------------------------------------ through the API


def test_free_wording_changes_the_view(assembly, script) -> None:
    move = {"section": {"move": {"toward": "left"}}}
    model = script([("set_3d_view", move)], "I moved the cut a bit to the left [T1].")
    view = {
        "open": True,
        "selected": ["p2", "p4", "not there"],
        "selected_count": 3,
        "section": {"axis": "x", "position": 0.5, "flipped": False},
        "explosion": 0,
        "color_by": "release",
    }
    body = _ask(assembly, "Cut a bit further to the left", view=view)
    assert body["intent"] == "TOOL_ASSISTED"
    assert body["answer"] == "I moved the cut a bit to the left [T1]."
    section = {
        "axis": None,
        "through": None,
        "position": None,
        "move": {"toward": "left", "by": 0.1},
        "flip": False,
    }
    assert body["actions"] == _view(assembly, section=section)
    # The model knows the picture by names and settings, not by IDs.
    assert model.prompt["workspace"]["view"] == {
        "open": True,
        "selected_count": 3,
        "selected_parts": ["Bolt-1", "Shaft unit"],
        "section": {"axis": "x", "position": 0.5, "flipped": False},
        "explosion": 0,
        "color_by": "release",
        "pmi": False,
    }
    assert "p2" not in json.dumps(model.requests)


def test_the_model_sees_the_names_of_matching_parts_only(assembly, script) -> None:
    model = script(
        [("set_3d_view", _bolts("isolate"))],
        [("set_3d_view", {"parts": [{"do": "select", "parts": {"names": ["gearwheel"]}}]})],
        "Only the 3 bolts are visible [T1]. There is no gearwheel [T2].",
    )
    body = _ask(assembly, "I would like to concentrate on whatever is screwed in")
    assert body["actions"] == _view(assembly, ["p2", "p3", "p5"], "isolate")
    first, second = model.results()
    assert first["data"]["view_changes"] is True
    assert first["data"]["parts"] == [
        {"count": 3, "matching": 'match "bolt"', "names": ["Bolt-1", "Bolt-2"]}
    ]
    assert second["data"]["view_changes"] is False
    assert second["data"]["parts"][0]["not_found"] == ["gearwheel"]
    sent = json.dumps(model.requests)
    assert "Housing" not in sent and "Shaft unit" not in sent


def test_nothing_found_does_not_move_the_picture(assembly, script) -> None:
    lost = {"parts": [{"do": "select", "parts": {"names": ["gearwheel"]}}], "fit": True}
    lost["clear_selection"] = True
    script([("set_3d_view", lost)], "There is no gearwheel here [T1].")
    assert _ask(assembly, "Highlight the gearwheel")["actions"] == []
    script([("set_3d_view", {**lost, "look_from": "top"})], "Seen from the top [T1].")
    body = _ask(assembly, "Highlight the gearwheel, seen from above if you can")
    assert body["actions"] == _view(assembly, parts=[_step([])], look_from="top", fit=True)
    # Clearing the selection can be all that was asked for.
    script([("set_3d_view", {"clear_selection": True})], "Nothing is selected now [T1].")
    assert _ask(assembly, "I do not want anything marked")["actions"] == _view(
        assembly, parts=[_step([])]
    )


def test_understood_phrases_do_not_need_the_model(assembly, script) -> None:
    model = script()
    body = _ask(assembly, "Isolate all bolts")
    assert body["intent"] == "VIEWER_ISOLATE" and body["actions"]
    assert model.requests == []


def test_the_model_starts_the_clash_check(assembly, script) -> None:
    check = {"check_clashes": {"parts": {"names": ["bolt"]}, "against": {"names": ["housing"]}}}
    model = script([("set_3d_view", check)], "The result of the check is shown below [T1].")
    body = _ask(assembly, "I fear the screws do not fit through the housing")
    clashes = {
        "first": {"ids": ["p2", "p3", "p5"], "selected": False},
        "second": {"ids": ["occ-1"], "selected": False},
    }
    assert body["actions"] == _view(assembly, clashes=clashes)
    assert "do not know it" in model.requests[0]["system"]
    script([("set_3d_view", {"check_clashes": {}})], "The result is shown below [T1].")
    body = _ask(assembly, "Is it all going to fit together?")
    assert body["actions"] == _view(assembly, clashes={"first": None, "second": None})


def test_unknown_names_go_to_the_model(assembly, script) -> None:
    model = script(
        [("set_3d_view", _bolts())], "The parts that hold it together are the bolts [T1]."
    )
    body = _ask(assembly, "Highlight the fixings")
    assert body["intent"] == "TOOL_ASSISTED"
    assert body["actions"] == _view(assembly, ["p2", "p3", "p5"])
    assert "set_3d_view" in model.tools
    # "These" without a selection can mean what was talked about before.
    model = script([("set_3d_view", _bolts("hide"))], "The bolts are hidden [T1].")
    body = _ask(assembly, "Hide those")
    assert body["actions"] == _view(assembly, ["p2", "p3", "p5"], "hide")
    model = script()
    body = _ask(assembly, "Hide those", view={"selected": ["p2"], "selected_count": 1})
    assert body["actions"] == _view(assembly, parts=[_step([], "hide", selected=True)])
    assert model.requests == []


def test_without_an_answer_the_understood_part_counts(assembly, script) -> None:
    script()
    body = _ask(assembly, "Isolate the bolts and the gearwheels")
    assert body["intent"] == "VIEWER_ISOLATE"
    assert body["actions"] == _view(assembly, ["p2", "p3", "p5"], "isolate")
    assert body["answer"].endswith('I found no part that matches "gearwheels".')
    assert body["warnings"]


def test_the_model_can_build_on_earlier_answers(assembly, script) -> None:
    script()
    first = _ask(assembly, "Isolate all bolts")
    model = script([("set_3d_view", _bolts("hide"))], "The bolts are hidden [T1].")
    _ask(assembly, "Hide those", conversation=first["conversation_id"])
    [turn] = model.prompt["previous_turns"]
    assert turn["tools"] == [
        {
            "name": "set_3d_view",
            "arguments": {"parts": [{"do": "isolate", "parts": {"names": ["bolts"]}}]},
        }
    ]


def test_an_uncited_answer_keeps_the_change(assembly, script) -> None:
    script([("set_3d_view", {"remove_section": True})], "Done.")
    body = _ask(assembly, "Move away that cut, please")
    assert body["actions"] == _view(assembly, section="off")
    assert body["answer"] == "[T1] 3D view: without a cut."


def test_the_tool_needs_a_3d_view(assembly, script) -> None:
    model = script("Nothing")
    _ask(assembly, "Make it look nice", view=None)
    assert "set_3d_view" not in model.tools and "view" not in model.prompt["workspace"]
    model = script("Nothing")
    _ask(assembly, "Make it look nice")
    assert "set_3d_view" in model.tools
    assert "set_3d_view changes its picture" in json.dumps(model.requests[0]["system"])
    # No preview, no tool.
    bare = Assembly()
    bare.box_item, bare.box = bare.unit_item, bare.unit
    model = script("Nothing")
    _ask(bare, "Make it look nice")
    assert "set_3d_view" not in model.tools


def test_other_users_of_the_tools_do_not_get_it() -> None:
    # The MCP server and other registries have no page to show anything on.
    with SessionLocal() as db:
        principal = Principal("local-development-user", "Dev", ("administrator",))
        registry = EngineeringToolRegistry(db, principal, get_settings())
        registry.enable_proposals("test")
        assert "set_3d_view" not in registry.tools


def test_the_view_in_a_request_is_checked(assembly) -> None:
    pointer = {"item_id": str(assembly.box_item), "revision_id": str(assembly.box)}
    for view in (
        {"selected": ["x"] * 21},
        {"explosion": 3},
        {"picture": "data:image/png;base64,"},
        {"selected": ["\u0000"]},
    ):
        response = client.post(
            "/api/v1/ai/assistant/messages",
            headers=AUTH,
            json={"message": "Explode it", "context": {"item": pointer, "view": view}},
        )
        assert response.status_code == 422, view
