"""AI-15: the AI documentation stays in step with the code it describes."""

import re
from pathlib import Path
from unittest.mock import Mock

import pytest
from modelryx.assistant.tools import EngineeringToolRegistry
from modelryx.core.config import Settings, get_settings
from modelryx.engineering_search.evaluation import load_corpus

REPO = Path(__file__).resolve().parents[2]
DOCS = REPO / "docs"
AI_DOCS = DOCS / "ai"
SEARCH_DIR = Path(__file__).parent / "search"
DOC_FILES = sorted(AI_DOCS.glob("*.md"))
assert DOC_FILES, f"AI docs not found at {AI_DOCS}"
LINK = re.compile(r"\[[^\]]*\]\((?!https?://|mailto:)(?P<target>[^)\s]+)\)")


def _read(name: str) -> str:
    return (AI_DOCS / name).read_text(encoding="utf-8")


def _anchors(markdown: str) -> set[str]:
    anchors = set()
    for line in markdown.splitlines():
        if line.startswith("#"):
            title = line.lstrip("#").strip().casefold()
            title = re.sub(r"[^\w\- ]", "", title)
            anchors.add(title.replace(" ", "-"))
    return anchors


@pytest.mark.parametrize("doc", DOC_FILES, ids=lambda path: path.name)
def test_relative_links_within_docs_resolve(doc: Path) -> None:
    broken = []
    for match in LINK.finditer(doc.read_text(encoding="utf-8")):
        target = match.group("target")
        path_part, _, anchor = target.partition("#")
        resolved = (doc.parent / path_part).resolve() if path_part else doc
        if not resolved.is_relative_to(DOCS):
            continue  # links into source code; the test image holds docs only
        if not resolved.exists():
            broken.append(target)
        elif anchor and resolved.suffix == ".md":
            if anchor not in _anchors(resolved.read_text(encoding="utf-8")):
                broken.append(target)
    assert broken == [], f"{doc.name} has broken links: {broken}"


@pytest.mark.parametrize("doc", DOC_FILES, ids=lambda path: path.name)
def test_documented_ai_settings_exist(doc: Path) -> None:
    fields = {f"MODELRYX_{name.upper()}" for name in Settings.model_fields}
    documented = set(re.findall(r"MODELRYX_AI_[A-Z0-9_]+", doc.read_text(encoding="utf-8")))
    # Provider keys for the evaluation runner are read from the environment, not Settings.
    # MODELRYX_AI_GATEWAY_* style prefixes name a group of settings.
    documented = {
        name
        for name in documented
        if not name.startswith("MODELRYX_AI_EVAL") and not name.endswith("_")
    }
    assert documented - fields == set()


def test_tool_catalog_table_matches_the_registry() -> None:
    registry = EngineeringToolRegistry(Mock(), Mock(), get_settings())
    table = _read("tools.md").split("## Tool catalog", 1)[1].split("\n## ", 1)[0]
    documented = re.findall(r"^\| `([a-z_]+)` \|", table, flags=re.MULTILINE)
    assert documented == [tool.name for tool in registry.definitions]


def test_search_corpus_counts_in_the_docs_match_the_corpus() -> None:
    corpus = load_corpus(
        SEARCH_DIR / "search_reliability_v1.json", SEARCH_DIR / "search_reliability.schema.json"
    )
    cases = corpus["cases"] if isinstance(corpus, dict) else corpus
    locked = sum(1 for case in cases if case["partition"] == "locked")
    text = _read("engineering-search.md")
    assert f"expands to {len(cases)} version-controlled cases" in text
    assert f"({locked} locked, {len(cases) - locked}" in text
    assert f"| {locked} locked cases;" in text


@pytest.mark.parametrize(
    "fragment",
    [
        "are\nand is reserved",
        "are and is reserved",
        "sibling folder `../front`",
        "Other native provider adapters remain proposed",
        "and the\nFor the engineering agent",
    ],
)
def test_known_broken_sentences_stay_fixed(fragment: str) -> None:
    for doc in DOC_FILES:
        assert fragment not in doc.read_text(encoding="utf-8"), doc.name
