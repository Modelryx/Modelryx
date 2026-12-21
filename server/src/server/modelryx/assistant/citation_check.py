"""Check that cited claims in a model answer are backed by the evidence they cite (AI-11).

The tool loop already rejects answers whose ``[Tn]`` IDs do not refer to issued evidence
(membership). This module goes one step further, without a second model call: it splits the
answer into claims, pulls out the engineering facts it can check mechanically, and looks for
each one in the evidence the claim cites.

Checked facts:

* identifiers such as part numbers (``KST-1001``);
* measured values with a unit (``1.85 kg``, ``1850 g``, ``120 mm``), matched against any number
  in the cited evidence after unit conversion and allowing for the claim's rounding;
* revision codes (``revision B``);
* lifecycle states (``released``, ``working``, ``superseded``, ``obsolete``), unless negated.

A claim is a sentence. A sentence without a citation takes the citations of the next cited
sentence on the same line; a list or table line without one takes the citations of the nearest
cited line above it. Such a borrowed citation is a guess: when it does not back the sentence, the
sentence's facts count as uncited rather than as an unsupported claim, because the model never
cited them. ``[T1, T3]`` and ``[T1, from the search result]`` cite T1 (and T3).
Everything else (counts, comparisons, materials, free text) is not checked
here: the result is a lower bound on unsupported claims, not proof of entailment. The model claim
verifier (``modelryx.assistant.claim_verifier``, L1) checks those claims afterwards.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from typing import Any

UNSUPPORTED_WARNING = (
    "{count} cited statement(s) could not be matched to their evidence; check the linked sources."
)

# "[T1]", "[T1, T3]" and "[T1, from the search result]" all cite evidence.
_CITATION = re.compile(r"\[\s*(T\d+(?:\s*[,;]\s*T\d+)*)\s*(?:[,;:][^\[\]]*)?\]")
_CITATION_KEY = re.compile(r"T(\d+)")
_NO_MATCH = re.compile(
    r"\b(?:no|none of the)\s+(?:[\w-]+\s+){0,3}?(?:parts?|items?|revisions?|results?|matches|"
    r"assemblies)\b|\bnothing\s+(?:matched|matches|was found)\b|"
    r"\b(?:did not|didn't|could not|couldn't)\s+find\b|\bfound\s+no(?:thing)?\b",
    re.I,
)
_ANY_NUMBER = re.compile(r"\d+(?:\.\d+)?")
_IDENTIFIER = re.compile(r"\b[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)+\b")
# "2,700 kg/m³" is a density and "5 mm²" an area: only plain lengths and masses are matched.
_MEASURE = re.compile(r"(?<![\w.])(\d+(?:\.\d+)?)\s?(mm|cm|m|kg|g)\b(?!\s*/|[²³^])")
_REVISION = re.compile(r"\b[Rr]ev(?:ision)?\.?\s+([A-Z]{1,3})(?![\w-])")
# "revision ID 9fce...", "Revision ID:" and "revision I checked" name no revision code.
_NOT_REVISION_CODES = {"id", "ids", "i"}
_LIFECYCLE = re.compile(r"\b(released|working|superseded|obsolete)\b", re.I)
_NEGATIONS = {
    "not",
    "no",
    "never",
    "isn't",
    "aren't",
    "wasn't",
    "weren't",
    "nor",
    "without",
    "none",
    "neither",
    "didn't",
    "don't",
    "doesn't",
    "cannot",
    "can't",
}
# "returned 0 results", "found zero matches": the sentence reports an empty result.
_EMPTY_RESULT = re.compile(r"\b(?:returned|found|matched)\s+(?:no|0|zero)\b", re.I)
# Words before a part number searched for a negation ("it does not appear in KST-2002",
# "I did not run where-used for HRN-1002").
_IDENTIFIER_NEGATION_WINDOW = 6
# "released-scope query", "the current (working) scope": a where-used scope, not a state.
_SCOPE_AFTER = re.compile(r"^\)?[\s-]*scope\b", re.I)
_SCOPE_BEFORE = re.compile(r"\bcurrent\s*\($", re.I)
# Values compared across evidence ("a difference of 0.93 kg") may be the difference of two
# stated values; pairs are only tried among this many numbers per claim.
_MAX_DIFFERENCE_NUMBERS = 200
_COMPARISON = re.compile(
    r"\b(?:difference|differ\w*|heavier|lighter|longer|shorter|wider|narrower|thicker|"
    r"thinner|more|less|than|apart)\b",
    re.I,
)
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
# Record IDs are not quantities: digits inside a UUID must not support a stated value.
_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z*])")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}")
_LIST_LINE = re.compile(r"^\s*(?:[-*+•]|\d+[.)]|\|)")
_THOUSANDS = re.compile(r"(?<=\d),(?=\d{3}\b)")
# Base unit and factor for each supported unit.
_UNITS = {
    "mm": ("mm", 1.0),
    "cm": ("mm", 10.0),
    "m": ("mm", 1000.0),
    "kg": ("kg", 1.0),
    "g": ("kg", 0.001),
}


@dataclass
class UnsupportedClaim:
    text: str
    cited: list[str]
    facts: list[str]
    # "unsupported": no evidence states the fact; "miscited": other evidence does.
    reason: str


@dataclass
class CitationCheck:
    checked_claims: int = 0
    supported_claims: int = 0
    checked_facts: int = 0
    unsupported: list[UnsupportedClaim] = field(default_factory=list)
    # Checkable facts in sentences with no citation of their own or inherited.
    uncited_facts: list[str] = field(default_factory=list)

    @property
    def supported_claim_rate(self) -> float:
        return self.supported_claims / self.checked_claims if self.checked_claims else 1.0

    def stored(self) -> dict[str, Any]:
        return {
            "checked_claims": self.checked_claims,
            "supported_claims": self.supported_claims,
            "checked_facts": self.checked_facts,
            "unsupported": [asdict(claim) for claim in self.unsupported[:20]],
            "uncited_facts": self.uncited_facts[:20],
        }


@dataclass(frozen=True)
class _Fact:
    kind: str
    text: str
    value: Any = None


class _Evidence:
    def __init__(self, data: Any, summary: str, labels: Iterable[str]):
        raw = json.dumps(data, default=str, ensure_ascii=False) + "\n" + summary + "\n"
        raw += "\n".join(labels)
        self.text = raw.casefold()
        self.numbers = [
            float(value) for value in _NUMBER.findall(_THOUSANDS.sub("", _UUID.sub(" ", raw)))
        ]

    def states(self, fact: _Fact) -> bool:
        if fact.kind == "identifier":
            return re.search(rf"(?<![\w-]){re.escape(fact.value)}(?![\w-])", self.text) is not None
        if fact.kind == "lifecycle":
            return re.search(rf"\b{fact.value}\b", self.text) is not None
        if fact.kind == "revision":
            return (
                re.search(rf"revision(?:_code)?\W{{0,4}}{re.escape(fact.value)}\b", self.text)
                is not None
            )
        value, unit, tolerance = fact.value
        base, factor = _UNITS[unit]
        # The evidence may state the value in any unit of the same dimension.
        candidates = [
            (value * factor / other_factor, tolerance * factor / other_factor)
            for other_base, other_factor in _UNITS.values()
            if other_base == base
        ]
        return any(
            abs(number - candidate) <= limit + 1e-9 * max(1.0, abs(candidate))
            for number in self.numbers
            for candidate, limit in candidates
        )


def _word(word: str) -> str:
    return word.strip(",;:()*.!?").casefold()


def _facts(sentence: str) -> list[_Fact]:
    text = _CITATION.sub(" ", sentence)
    facts: list[_Fact] = []
    # A negated sentence ("Released assemblies were not checked", "I did not check whether
    # revision C is released") makes no claim that a state is in the evidence, an empty-result
    # sentence ("a search for OSP-1005 returned no passages") none that a part is, and neither
    # does a part number right after a negation ("it does not appear in KST-2002"). Values and
    # revision codes are still checked.
    words = {_word(word) for word in text.split()}
    negated = bool(words & _NEGATIONS) or _EMPTY_RESULT.search(text) is not None
    empty_result = _EMPTY_RESULT.search(text) is not None
    for match in _IDENTIFIER.finditer(text):
        if empty_result:
            break
        before = text[: match.start()].split()[-_IDENTIFIER_NEGATION_WINDOW:]
        if {_word(word) for word in before} & _NEGATIONS:
            continue
        if any(character.isdigit() for character in match.group()):
            facts.append(_Fact("identifier", match.group(), match.group().casefold()))
    for match in _MEASURE.finditer(_THOUSANDS.sub("", text)):
        number, unit = match.groups()
        decimals = len(number.split(".")[1]) if "." in number else 0
        tolerance = 0.5 * 10**-decimals
        facts.append(_Fact("measure", match.group(), (float(number), unit, tolerance)))
    for match in _REVISION.finditer(text):
        if match.group(1).casefold() in _NOT_REVISION_CODES:
            continue
        facts.append(_Fact("revision", match.group(), match.group(1).casefold()))
    for match in _LIFECYCLE.finditer(text):
        if negated:
            break
        if _SCOPE_AFTER.search(text[match.end() :]) or _SCOPE_BEFORE.search(
            text[: match.start()]
        ):
            continue
        facts.append(_Fact("lifecycle", match.group(), match.group().casefold()))
    return facts


def citation_keys(text: str) -> set[str]:
    """The evidence numbers (``"1"`` for ``[T1]``) that ``text`` cites."""
    return {
        number for group in _CITATION.findall(text) for number in _CITATION_KEY.findall(group)
    }


def claims(answer: str) -> list[tuple[str, set[str]]]:
    """Split ``answer`` into sentences, each with the evidence keys it relies on."""
    return [(sentence, cited) for sentence, cited, _explicit in _claims(answer)]


def _claims(answer: str) -> list[tuple[str, set[str], bool]]:
    """Sentences with their evidence keys, and whether the sentence cites them itself."""
    claims: list[tuple[str, set[str], bool]] = []
    inherited: set[str] = set()
    lines = answer.splitlines()
    for line_number, line in enumerate(lines):
        if not line.strip():
            continue
        # A table's header row ("| Revision | Released |") names columns, not facts.
        following = lines[line_number + 1] if line_number + 1 < len(lines) else ""
        if line.lstrip().startswith("|") and _TABLE_RULE.match(following):
            continue
        sentences = [part for part in _SENTENCE.split(line.strip()) if part.strip()]
        keys = [{f"T{number}" for number in citation_keys(part)} for part in sentences]
        line_keys = set().union(*keys) if keys else set()
        for index, sentence in enumerate(sentences):
            if keys[index]:
                claims.append((sentence, keys[index], True))
                continue
            cited = next((later for later in keys[index + 1 :] if later), set())
            if not cited and _LIST_LINE.match(line):
                cited = inherited
            claims.append((sentence, cited, False))
        if line_keys:
            inherited = line_keys
    return claims


def is_uncited_empty_result(answer: str, question: str) -> bool:
    """Whether ``answer`` only reports that nothing matched the question.

    Such an answer ("No Heron part weighs more than 10 kg") needs no citation: it adds no
    number, part number, revision or state beyond the question. Any other uncited answer
    still falls back to the verified evidence.
    """
    return bool(_NO_MATCH.search(answer)) and states_only_question_facts(answer, question)


def states_only_question_facts(answer: str, question: str) -> bool:
    """Whether every checkable fact in ``answer`` is already in ``question``."""
    asked = re.sub(r"\s+", "", question).casefold()
    # Any other number ("Use 9.5 Nm", a part number) is a value the evidence must back.
    question_numbers = set(_ANY_NUMBER.findall(question))
    if any(number not in question_numbers for number in _ANY_NUMBER.findall(answer)):
        return False
    return all(
        re.sub(r"\s+", "", fact.text).casefold() in asked
        for sentence, _cited, _explicit in _claims(answer)
        for fact in _facts(sentence)
    )


def _states_difference(fact: _Fact, sources: list[_Evidence]) -> bool:
    """Whether a measure is the difference of two values stated in the cited evidence."""
    if fact.kind != "measure":
        return False
    numbers = sorted({number for source in sources for number in source.numbers})
    numbers = numbers[:_MAX_DIFFERENCE_NUMBERS]
    value, _unit, tolerance = fact.value
    # Both values carry rounding, so the difference may be off by up to twice the tolerance.
    limit = 2 * tolerance + 1e-9
    return any(
        abs((high - low) - value) <= limit
        for index, low in enumerate(numbers)
        for high in numbers[index + 1 :]
    )


def check_citations(
    answer: str, evidence: Iterable[tuple[str, Any]], question: str = ""
) -> CitationCheck:
    """Check ``answer`` against ``(key, EvidenceResult)`` pairs issued by the tool loop.

    An identifier the user typed that no evidence contains (a typo such as "OP-1003" for
    OSP-1003) is the answer quoting the question, not a claim, so it is not checked.
    """
    asked = {match.group().casefold() for match in _IDENTIFIER.finditer(question)}
    sources = {
        key: _Evidence(
            result.data,
            result.summary,
            [ref.label for ref in result.references]
            + [ref.item_number for ref in result.references if ref.item_number],
        )
        for key, result in evidence
    }
    check = CitationCheck()
    for sentence, cited, explicit in _claims(answer):
        facts = [
            fact
            for fact in _facts(sentence)
            if not (
                fact.kind == "identifier"
                and fact.value in asked
                and not any(source.states(fact) for source in sources.values())
            )
        ]
        if not facts:
            continue
        if not cited:
            check.uncited_facts.extend(fact.text for fact in facts)
            continue
        cited_sources = [sources[key] for key in sorted(cited) if key in sources]
        missing = [
            fact
            for fact in facts
            if not any(source.states(fact) for source in cited_sources)
            and not (_COMPARISON.search(sentence) and _states_difference(fact, cited_sources))
        ]
        if missing and not explicit:
            # The citation was borrowed from a neighbouring sentence, not given by the model.
            check.uncited_facts.extend(fact.text for fact in facts)
            continue
        check.checked_claims += 1
        check.checked_facts += len(facts)
        if not missing:
            check.supported_claims += 1
            continue
        elsewhere = all(any(source.states(fact) for source in sources.values()) for fact in missing)
        check.unsupported.append(
            UnsupportedClaim(
                text=sentence[:300],
                cited=sorted(cited),
                facts=[fact.text for fact in missing],
                reason="miscited" if elsewhere else "unsupported",
            )
        )
    return check


def _evidence_identifiers(result: Any) -> set[str]:
    raw = json.dumps(result.data, default=str, ensure_ascii=False) + "\n" + result.summary
    raw += "\n" + "\n".join(
        [ref.label for ref in result.references]
        + [ref.item_number for ref in result.references if ref.item_number]
    )
    return set(_IDENTIFIER.findall(raw))


def _prefix_typo(written: str, known: str) -> bool:
    """Whether ``written`` is ``known`` with one letter of its prefix added, dropped or changed.

    Only the part before the first hyphen may differ ("OP-2001" for OSP-2001), so a different
    number such as FLC-1003 for FLC-1002 is never treated as a typo.
    """
    head, _, tail = written.partition("-")
    known_head, _, known_tail = known.partition("-")
    if tail != known_tail or head == known_head or abs(len(head) - len(known_head)) > 1:
        return False
    if len(head) == len(known_head):
        return sum(a != b for a, b in zip(head, known_head, strict=True)) == 1
    short, long = sorted((head, known_head), key=len)
    return any(long[:index] + long[index + 1 :] == short for index in range(len(long)))


def tidy_answer(answer: str, evidence: Iterable[tuple[str, Any]], question: str = "") -> str:
    """Correct part number typos and drop uncited mentions of parts from unused evidence.

    - A part number that neither the evidence nor the question contains, but that matches
      exactly one evidence part number except for one letter of its prefix ("OP-2001" for
      OSP-2001), is rewritten to the evidence's spelling.
    - An uncited sentence that names a part number found only in knowledge passages the answer
      never cites (the model explaining a passage it did not use) is removed: that part is not
      part of the answer, and naming it reads as if it were.
    """
    evidence = list(evidence)
    pairs = [(key, _evidence_identifiers(result)) for key, result in evidence]
    passages = {key for key, result in evidence if result.sources}
    if not pairs:
        return answer
    asked = set(_IDENTIFIER.findall(question))
    everywhere = set().union(*(identifiers for _key, identifiers in pairs))
    known = everywhere | asked

    def correct(match: re.Match[str]) -> str:
        written = match.group()
        if written in known:
            return written
        candidates = [identifier for identifier in everywhere if _prefix_typo(written, identifier)]
        return candidates[0] if len(candidates) == 1 else written

    answer = _IDENTIFIER.sub(correct, answer)

    cited_keys = {f"T{number}" for number in citation_keys(answer)}
    if not cited_keys:
        return answer
    used = set().union(
        *(identifiers for key, identifiers in pairs if key in cited_keys or key not in passages)
    )
    unused_only = everywhere - used - asked
    if not unused_only:
        return answer
    lines = []
    for line in answer.split("\n"):
        sentences = _SENTENCE.split(line)
        kept = [
            sentence
            for sentence in sentences
            if citation_keys(sentence) or not set(_IDENTIFIER.findall(sentence)) & unused_only
        ]
        if len(kept) == len(sentences):
            lines.append(line)
        elif any(part.strip() for part in kept):
            lines.append(" ".join(kept))
    return "\n".join(lines)
