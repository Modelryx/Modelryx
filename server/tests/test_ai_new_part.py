"""Ask Modelryx prepares a new part from a description. The CAD worker builds it after Confirm."""

import uuid

import pytest
from auth_helpers import AUTH
from modelryx.actions.audit_check import unconfirmed_writes
from modelryx.api.main import app
from modelryx.assistant.part_forms import MAX_TURNS, PartWords, Said, check_words, describe
from modelryx.assistant.part_requests import asks_for_new_part, continues
from modelryx.cad import part_drafts
from modelryx.core.config import get_settings
from modelryx.core.db import SessionLocal
from modelryx.models import PartDraft
from modelryx_worker_sdk.part_form import read_form
from sqlalchemy import delete
from test_ai_controlled_actions import propose
from test_assistant_actions import FakeAdapter
from test_part_drafts import WORKER
from test_revision_approval_workflow import client, role_auth

PLATE = "Make a 100 x 60 x 10 mm plate"


@pytest.mark.parametrize(
    "message",
    [
        "Make a 100 x 60 x 10 mm plate with a 6 mm hole in every corner",
        "Please create an L bracket 50x50x5, 40 long",
        "Design a round flange with 6 holes on a bolt circle",
        "can you build a new part",
        "Create a new part",
        "I need a 100x60 plate",
        "I want to make a U channel",
        "Generate a small steel mounting plate 80 by 40",
        "Make me a gear with 20 teeth",
        "Can you make a 20 mm cube?",
    ],
)
def test_messages_that_ask_for_a_new_part(message):
    assert asks_for_new_part(message)


@pytest.mark.parametrize(
    "message",
    [
        "Make the plate 120 mm wide",
        "Make this part thicker",
        "Make a drawing of this part",
        "Make a list of plates",
        "Create a copy of the bracket",
        "Create a change request for the bracket",
        "I need a bracket",
        "I need the bracket PART-12",
        "Which plates are 10 mm thick?",
        "How do I make a plate?",
        "Show me brackets",
        "Create a new revision of the plate",
        "Find a 100 x 60 plate",
        "Create a parts list",
        "Change the pad length to 12 mm",
        "Build a summary of parts",
    ],
)
def test_other_messages(message):
    assert not asks_for_new_part(message)


def test_which_messages_go_on_about_the_part():
    waiting, prepared = {"waiting": True}, {"waiting": False}
    for message in ("8 mm", "thickness 8", "an L bracket", "Make the holes 8 mm", "use M8 instead"):
        assert continues(message, waiting), message
    for message in ("No, make it 120 wide", "and add a slot in the middle", "use M8 instead"):
        assert continues(message, prepared), message
    for message in ("Where is it used?", "Which parts are steel?", "Submit this for review"):
        assert not continues(message, waiting), message
    assert not continues("Kestrel 8", prepared)


@pytest.mark.parametrize(
    ("text", "said", "not_said"),
    [
        ("100x60x10mm plate", [100, 60, 10], [6, 1000]),
        ("100mm x60mm, 8 thick", [100, 60, 8], [68]),
        ("10 x 6 cm plate, 5 mm thick", [100, 60, 5], [50]),
        ("4 x 2 x 1/4 inch", [101.6, 50.8, 6.35], []),
        ('1 1/2" wide', [38.1], [1, 1.5]),
        ("plate 100 x 60 with 4 holes", [100, 60], [4]),
        ("4 x 9 mm holes and 6 M5 threaded holes", [9], [4, 6, 5]),
        ("4 6.6 mm holes", [6.6], [4]),
        ("a 50 x 30 pocket, 4 deep", [50, 30, 4], []),
        ("ø20 hole, R5 corners", [20, 5, 10], []),
        ("a 6,6 mm hole", [6.6], [66]),
        ("1,200 mm long", [1200], []),
        ("a hole of 10 in the middle", [10], []),
        ("ten mm thick", [10], []),
        ("steel S235JR with an M6 thread", [], [235, 6]),
        ("0.5 m long", [500], [0.5]),
        ("100 毫米 x 6 厘米", [100, 60], [6]),
    ],
)
def test_sizes_are_looked_up_in_the_words_of_the_user(text, said, not_said):
    found = Said([text])
    assert [value for value in said if not found.has(value)] == []
    assert [value for value in not_said if found.has(value)] == []


def check(text: str, **words):
    return check_words(PartWords.model_validate(words), Said([text]))


SIZES = {"width": 100, "depth": 60, "thickness": 10}


def test_a_size_that_was_not_said_is_asked_for_and_never_made_up():
    outcome = check("a 100 x 60 plate with 4 holes", shape="plate", sizes=SIZES, holes=[{}])
    assert outcome.kind == "question"
    assert outcome.missing == ["the thickness of the plate", "the diameter of the hole"]
    # The count is no thickness.
    four = {**SIZES, "thickness": 4}
    assert check("a 100 x 60 plate with 4 holes", shape="plate", sizes=four).missing
    pocket = {"width": 30, "height": 20}
    text = "a 100 x 60 x 10 plate with a 30 x 20 pocket"
    assert check(text, shape="plate", sizes=SIZES, pockets=[pocket]).missing == [
        "the depth of the pocket"
    ]
    through = check(text.replace("pocket", "cutout"), shape="plate", sizes=SIZES, pockets=[pocket])
    assert through.kind == "ready"
    assert check("a part", shape=None).missing == ["the shape"]
    assert check("a gear", shape="other").kind == "other"


def test_small_values_are_assumed_and_marked():
    outcome = check(
        "100 x 60 x 10 steel plate, 6 mm holes in the corners, rounded",
        name="Motor  plate",
        shape="plate",
        sizes=SIZES,
        corner_radius=8,
        material="Steel",
        holes=[{"name": "mounting", "diameter": 6, "corners": {}}],
    )
    assert outcome.kind == "ready", outcome
    assert outcome.name == "Motor plate"
    assert outcome.assumed == ["corner_radius", "MountingHole.positions"]
    [hole] = outcome.form["holes"]
    assert hole["positions"] == [[9, 9], [91, 9], [91, 51], [9, 51]]
    rows = describe(read_form(outcome.form), outcome.assumed)
    assert [(row["label"], row["value"]) for row in rows if row["assumed"]] == [
        ("Corner radius", "8 mm"),
        ("Mounting hole: position", "(9, 9) (91, 9) (91, 51) (9, 51)"),
    ]
    assert {"label": "Width", "value": "100 mm", "assumed": False} in rows
    # A material that nobody mentioned is left out.
    assert "material" not in check(PLATE, shape="plate", sizes=SIZES, material="S235JR").form


@pytest.mark.parametrize(
    ("text", "hole", "expected", "assumed"),
    [
        ("holes 10 mm from the edges, 6 mm", {"diameter": 6, "corners": {"edge_distance": 10}},
         {"diameter": 6, "positions": [[10, 10], [90, 10], [90, 50], [10, 50]]}, []),
        ("a 6 mm hole in the middle", {"diameter": 6}, {"positions": [[50, 30]]}, []),
        ("a 6 mm hole", {"diameter": 6}, {"positions": [[50, 30]]}, ["Hole.positions"]),
        ("two 6 mm holes, 40 apart", {"diameter": 6, "row": {"count": 2, "spacing": 40}},
         {"positions": [[30, 30], [70, 30]]}, []),
        ("two 6 mm holes", {"diameter": 6, "row": {"count": 2}},
         {"positions": [[25, 30], [75, 30]]}, ["Hole.positions"]),
        ("tapped M6 in the center", {"thread": "M6"}, {"thread": "M6"}, []),
        ("M6 holes in the center", {"thread": "m6"}, {"thread": "M6"}, ["Hole.thread"]),
        ("a hole for an M6 screw in the center", {"screw": "M6"}, {"diameter": 6.6},
         ["Hole.diameter"]),
        ("sunk M6 screw in the center", {"screw": "M6", "screw_head_sunk": True},
         {"diameter": 6.6, "counterbore": {"diameter": 11, "depth": 6.4}},
         ["Hole.diameter", "Hole.counterbore"]),
        ("6 mm at 20, 15", {"diameter": 6, "positions": [[20, 15]]}, {"positions": [[20, 15]]}, []),
        ("6 mm somewhere", {"diameter": 6, "positions": [[20, 15]]}, {}, ["Hole.positions"]),
    ],
)  # fmt: skip
def test_holes(text, hole, expected, assumed):
    outcome = check(f"{PLATE}, {text}", shape="plate", sizes=SIZES, holes=[hole])
    assert outcome.kind == "ready", outcome
    [found] = outcome.form["holes"]
    assert {key: found[key] for key in expected} == expected
    assert outcome.assumed == assumed


def test_holes_on_the_wall_of_a_bracket_and_on_a_disc():
    bracket = check(
        "L bracket 50 x 50 x 5, 40 long, two 6 mm holes in each leg",
        shape="l_bracket",
        sizes={"width": 50, "height": 50, "depth": 40, "thickness": 5},
        holes=[{"diameter": 6, "face": face, "row": {"count": 2}} for face in ("base", "wall")],
    )
    assert bracket.kind == "ready", bracket
    disc = check(
        "washer 40 outside, 20 inside, 3 thick",
        shape="disc",
        sizes={"diameter": 40, "thickness": 3},
        holes=[{"diameter": 20}],
    )
    assert disc.form["holes"][0]["positions"] == [[0, 0]] and disc.assumed == []


def test_the_direction_of_a_slot_is_shown_if_it_was_assumed():
    slot = {"width": 8, "length": 40}
    outcome = check(f"{PLATE} with an 8 x 40 slot", shape="plate", sizes=SIZES, slots=[slot])
    assert outcome.assumed == ["Slot.angle", "Slot.center"]
    rows = describe(read_form(outcome.form), outcome.assumed)
    assert {"label": "Slot: angle", "value": "0°", "assumed": True} in rows


def test_what_the_form_has_no_place_for_is_said_only_if_the_user_asked_for_it():
    outcome = check(
        f"{PLATE} with chamfers", shape="plate", sizes=SIZES, left_out=["1 mm chamfers", "gloss"]
    )
    assert outcome.left_out == ["1 mm chamfers"]


# The conversation ------------------------------------------------------------------------------


@pytest.fixture
def chat(monkeypatch):
    """A worker that builds parts, and a model that plays what ``chat.model`` gives it."""
    monkeypatch.setattr(part_drafts, "editing_workers", lambda *_: chat.workers)
    base = get_settings()

    class Chat:
        workers = [WORKER]
        conversation = None

        def settings(self, enabled=True, **changes):
            from modelryx.services.ai import AiGateway

            monkeypatch.setattr(AiGateway, "chat_enabled", property(lambda _: enabled))
            app.dependency_overrides[get_settings] = lambda: base.model_copy(
                update={
                    "cad_editing_enabled": True,
                    "ai_assistant_actions_enabled": True,
                    "ai_tool_calling_enabled": True,
                    "ai_claim_verifier_enabled": False,
                    **changes,
                }
            )

        def model(self, *turns):
            adapter = FakeAdapter([[("fill_in_part_form", turn)] for turn in turns])
            adapter.sent = []
            first = adapter.initial_tool_messages
            adapter.initial_tool_messages = lambda user: adapter.sent.append(user) or first(user)
            monkeypatch.setattr("modelryx.services.ai.create_chat_adapter", lambda _: adapter)
            return adapter

        def say(self, message, headers=AUTH):
            response = client.post(
                "/api/v1/ai/assistant/messages",
                headers=headers,
                json={"message": message, "context": {}, "conversation_id": self.conversation},
            )
            assert response.status_code == 201, response.text
            self.conversation = response.json()["conversation_id"]
            return response.json()

    chat = Chat()
    chat.settings()
    chat.model()
    clear()
    yield chat
    clear()
    app.dependency_overrides.pop(get_settings, None)


def clear():
    with SessionLocal() as db:
        db.execute(delete(PartDraft))
        db.commit()


def confirm(proposal_id, headers=AUTH):
    return client.post(
        f"/api/v1/ai/actions/proposals/{proposal_id}/confirm",
        headers=headers,
        json={"confirmed": True, "idempotency_key": f"key-{uuid.uuid4()}"},
    )


def test_a_part_is_asked_about_corrected_confirmed_and_queued(chat):
    corners = [{"diameter": 6, "corners": {}}]
    words = {"name": "Motor plate", "shape": "plate", "holes": corners}
    # The model makes up a thickness. Modelryx notices.
    adapter = chat.model({**words, "sizes": SIZES})
    asked = chat.say("Make a 100 x 60 plate with a 6 mm hole in every corner")
    assert asked["intent"] == "NEW_PART" and asked["proposals"] == []
    assert asked["answer"] == "I still need the thickness of the plate. What should I use?"
    assert adapter.tools == [{"fill_in_part_form"}]

    adapter = chat.model({**words, "sizes": {**SIZES, "thickness": 8}})
    ready = chat.say("8 mm")
    # The model gets the whole description and its own form.
    assert "every corner" in adapter.sent[0] and '"form"' in adapter.sent[0]
    [first] = ready["proposals"]
    assert (first["tool_name"], first["status"]) == ("create_part", "PENDING")
    assert first["preview"]["title"] == "Make a new part: Motor plate"
    assert "were not in your description" in ready["answer"]

    chat.model({**words, "sizes": {**SIZES, "width": 120, "thickness": 8}})
    corrected = chat.say("No, make it 120 wide")
    [second] = corrected["proposals"]
    sizes = {row["label"]: row for row in second["preview"]["sizes"]}
    assert sizes["Width"] == {"label": "Width", "value": "120 mm", "assumed": False}
    assert sizes["Hole: position"]["assumed"] is True
    # The version that it corrects can no longer be confirmed.
    assert confirm(first["id"]).status_code == 409

    with SessionLocal() as db:
        assert db.get(PartDraft, uuid.UUID(second["id"])) is None
    result = confirm(second["id"]).json()
    assert result["status"] == "SUCCEEDED", result
    draft_id = result["result"]["part_draft_id"]
    draft = client.get(f"/api/v1/part-drafts/{draft_id}", headers=AUTH).json()
    assert (draft["status"], draft["name"]) == ("QUEUED", "Motor plate")
    assert draft["form"]["sizes"] == {"width": 120, "depth": 60, "thickness": 8}
    # Its page shows what was confirmed, with the same marks.
    assert draft["sizes"] == second["preview"]["sizes"]
    with SessionLocal() as db:
        report = unconfirmed_writes(db)
    assert [row for row in report["unconfirmed"] if row["proposal_id"] == second["id"]] == []
    # The conversation can be opened again.
    stored = client.get(f"/api/v1/ai/assistant/conversations/{chat.conversation}", headers=AUTH)
    assert stored.json()["messages"][-1]["response"]["proposals"][0]["id"] == second["id"]


def test_another_question_ends_the_part(chat):
    chat.model({"shape": "plate", "sizes": {"width": 100, "depth": 60}})
    assert "thickness" in chat.say("Make a 100 x 60 plate")["answer"]
    adapter = chat.model({"shape": "disc", "sizes": {"diameter": 50, "thickness": 5}})
    other = chat.say("Make a disc 50 mm, 5 thick")
    assert other["proposals"][0]["preview"]["title"] == "Make a new part: Disc"
    # A new part does not build on the words of the last one.
    assert "100 x 60" not in adapter.sent[0]


def test_the_model_corrects_its_mistakes_but_not_the_sizes_of_the_user(chat):
    wrong = {"shape": "plate", "sizes": SIZES, "holes": [{"diameter": 6, "face": "inside"}]}
    right = {**wrong, "holes": [{"diameter": 6}]}
    adapter = chat.model({"shape": "square"}, wrong, right)
    assert len(chat.say(f"{PLATE} with a 6 mm hole")["proposals"]) == 1
    assert adapter.turns == []

    outside = {
        "shape": "plate",
        "sizes": SIZES,
        "holes": [{"diameter": 6, "positions": [[150, 5]]}],
    }
    adapter = chat.model(outside, outside, right)
    refused = chat.say(f"{PLATE} with a 6 mm hole at 150, 5")
    assert refused["proposals"] == [] and "not completely on the top face" in refused["answer"]
    assert len(adapter.turns) == 1  # It is not asked a third time.

    chat.model(*[{"shape": "square"}] * MAX_TURNS)
    assert "did not give a usable answer" in chat.say(PLATE)["answer"]
    chat.model({"shape": "other"})
    assert "I can't make this part" in chat.say("Make a gear with 20 teeth")["answer"]


def test_reasons_why_there_is_no_part(chat):
    def reason(headers=AUTH):
        chat.conversation = None
        body = chat.say(PLATE, headers)
        assert body["intent"] == "GUIDANCE" and body["proposals"] == []
        return body["answer"]

    assert "Only designers" in reason(role_auth("reader"))
    chat.settings(enabled=False)
    assert "needs an AI provider" in reason()
    chat.settings(ai_assistant_actions_enabled=False)
    assert "turned off" in reason()
    chat.settings(cad_editing_enabled=False)
    assert "turned off" in reason()
    chat.settings()
    chat.workers = []
    assert "No CAD worker that can build new parts" in reason()


def test_proposal_through_the_api_follows_the_same_rules(chat):
    form = {"shape": "plate", "sizes": SIZES}
    assert propose("create_part", {"name": "A", "form": {"shape": "gear"}}).status_code == 422
    assert propose("create_part", {"name": " ", "form": form}).status_code == 422
    reader = propose("create_part", {"name": "A", "form": form}, headers=role_auth("reader"))
    assert reader.status_code == 403
    proposals = [
        propose("create_part", {"name": "A", "form": form}).json()["id"]
        for _ in range(part_drafts.MAX_OPEN_DRAFTS + 1)
    ]
    results = [confirm(proposal).json() for proposal in proposals]
    assert [row["status"] for row in results] == ["SUCCEEDED"] * 5 + ["FAILED"]
    assert "already have 5" in results[-1]["error"]["message"]
