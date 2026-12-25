"""AI-14: fixed system prompts are well-formed and identical on every call."""

import re
import uuid
from unittest.mock import Mock

import pytest
from modelryx.assistant.claim_verifier import VERIFIER_SYSTEM
from modelryx.assistant.tool_loop import ASSEMBLY_IMPACT_SYSTEM, SYSTEM, VIEWER_SYSTEM
from modelryx.duplicate_detection.reasoner import SYSTEM_PROMPT as DUPLICATE_SYSTEM
from modelryx.engineering_search.interpreter import (
    SEARCH_INTERPRETER_SYSTEM,
    AISearchInterpreter,
    deterministic_interpret,
)
from modelryx.engineering_search.models import AISearchRequest, SearchContext
from modelryx.services.ai_adapters import REQUIRE_TOOL_INSTRUCTION
from search_model_doubles import echo_model

PROMPTS = {
    "search interpreter": SEARCH_INTERPRETER_SYSTEM,
    "assistant tool loop": SYSTEM,
    "assembly impact": ASSEMBLY_IMPACT_SYSTEM,
    "3D view": VIEWER_SYSTEM,
    "duplicate reasoner": DUPLICATE_SYSTEM,
    "required tool instruction": REQUIRE_TOOL_INSTRUCTION,
    "claim verifier": VERIFIER_SYSTEM,
}

# A sentence may start with a capital letter or with a schema/tool identifier such as
# search_items or previous_turns. Anything else is a fragment left behind by an edit.
SENTENCE_START = re.compile(r"[.;:]\s+(?P<word>[^\s]+)")


@pytest.mark.parametrize("name", PROMPTS)
def test_prompt_sentences_start_cleanly(name: str) -> None:
    prompt = PROMPTS[name]
    fragments = [
        match.group("word")
        for match in SENTENCE_START.finditer(prompt)
        if prompt[match.start()] == "."
        and not match.group("word")[0].isupper()
        and "_" not in match.group("word")
        and not match.group("word").startswith(("'", '"', "["))
    ]
    assert fragments == [], f"{name} prompt has sentence fragments: {fragments}"


@pytest.mark.parametrize("name", PROMPTS)
def test_prompt_has_no_repeated_sentence(name: str) -> None:
    sentences = [
        sentence.strip()
        for sentence in re.split(r"(?<=\.)\s+", PROMPTS[name])
        if len(sentence.strip()) > 1
    ]
    assert len(sentences) == len(set(sentences)), f"{name} prompt repeats a sentence"


def test_search_interpreter_prompt_states_the_similarity_rule_once() -> None:
    assert "context. Similarity" not in SEARCH_INTERPRETER_SYSTEM
    assert SEARCH_INTERPRETER_SYSTEM.count("Similarity requires") == 1
    assert "current_revision_id" in SEARCH_INTERPRETER_SYSTEM
    assert "source_item_revision_id" in SEARCH_INTERPRETER_SYSTEM


def test_search_interpreter_sends_the_same_system_prompt_on_every_call() -> None:
    gateway = Mock()
    gateway.chat_enabled = True
    gateway.structured_chat.side_effect = lambda **kwargs: echo_model(kwargs["payload"]["query"])
    interpreter = AISearchInterpreter(gateway)

    first, _, _, _ = interpreter.interpret(AISearchRequest(query="find steel brackets"))
    interpreter.interpret(
        AISearchRequest(
            query="parts similar to this",
            context=SearchContext(current_item_id=uuid.uuid4(), current_revision_id=uuid.uuid4()),
        )
    )
    interpreter.interpret(AISearchRequest(query="only the released ones"), first)
    previous, _, _ = deterministic_interpret(AISearchRequest(query="aluminum parts"))
    interpreter.interpret(AISearchRequest(query="with holes"), previous)

    systems = [call.kwargs["system"] for call in gateway.structured_chat.call_args_list]
    assert len(systems) == 4
    assert set(systems) == {SEARCH_INTERPRETER_SYSTEM}
