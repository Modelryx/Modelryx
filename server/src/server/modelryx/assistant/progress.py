"""Progress of one Ask Modelryx answer while it is worked out (S8 streaming).

The assistant reports what it is doing ("Searching parts...") and, once tool evidence exists,
the model's answer text as it is written. Nothing here is stored: the final, validated answer
is still built and saved exactly as without streaming, and replaces any streamed draft.
"""

from typing import Protocol

# What each read-only tool is doing, in words a user understands.
FILLING_IN_FORM = "Working out the sizes"
TOOL_STATUS = {
    "search_items": "Searching parts",
    "get_item_revision": "Reading the revision",
    "get_where_used": "Checking where it is used",
    "get_bom": "Reading the bill of materials",
    "get_revision_history": "Reading the revision history",
    "get_item_properties": "Reading part properties",
    "get_processing_status": "Checking processing status",
    "find_similar_parts": "Looking for similar parts",
    "search_documents": "Searching indexed documents",
    "search_knowledge": "Searching engineering knowledge",
    "set_3d_view": "Changing the 3D view",
    "suggest_questions": "Finding questions that fit",
}
READING_QUESTION = "Reading the question"
WRITING_ANSWER = "Writing the answer"
CHECKING_SOURCES = "Checking the answer against its sources"
LOOKING_UP = "Looking up Modelryx data"


def tool_status(name: str) -> str:
    return TOOL_STATUS.get(name, LOOKING_UP)


class AnswerProgress(Protocol):
    def status(self, message: str) -> None:
        """What the assistant is doing now."""

    def text(self, delta: str) -> None:
        """More draft answer text from the model."""

    def reset(self) -> None:
        """Discard the draft: the model went on to call tools instead of answering."""
