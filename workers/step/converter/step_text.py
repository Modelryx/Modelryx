"""Reads single entities from the text of a STEP file (ISO 10303-21), without a CAD library."""

import re
from collections import defaultdict
from functools import cached_property
from pathlib import Path

# Possessive, so that a broken file cannot make the search explode.
_STRING = r"'[^']*+'"
_COMMENT = re.compile(rf"({_STRING})|/\*.*?\*/", re.S)
_STATEMENT = re.compile(rf"#(\d+)\s*+=\s*+((?:[^';]++|{_STRING})*+);")
_TOKEN = re.compile(
    r"\s*+(?:#(?P<ref>\d+)|(?P<string>(?:'[^']*+')++)|(?P<word>[A-Za-z_]\w*+)|\.(?P<enum>\w++)\."
    r"|(?P<number>[-+]?\d++(?:\.\d*+)?(?:[Ee][-+]?\d++)?)|(?P<sign>[(),$*]))"
)
_TYPE_BEFORE = re.compile(r"([A-Z]\w*+)\s*+\(")
_STRINGS = re.compile(_STRING)
_HEX = re.compile(r"\\X([24])\\((?:[0-9A-Fa-f]{4})*+)\\X0\\")
_BYTE = re.compile(r"\\X\\([0-9A-Fa-f]{2})")
_PAGE = re.compile(r"\\S\\(.)", re.S)


class Ref(int):
    """The number of another entity."""


class Enum(str):
    """A value such as .MILLI."""


def decode_text(value: str) -> str:
    """The characters of a STEP string, which has its own codes for everything beyond ASCII."""

    def wide(match: re.Match) -> str:
        encoding = "utf-16-be" if match[1] == "2" else "utf-32-be"
        return bytes.fromhex(match[2]).decode(encoding, "replace")

    value = _HEX.sub(wide, value)
    value = _BYTE.sub(lambda match: chr(int(match[1], 16)), value)
    value = _PAGE.sub(lambda match: chr(ord(match[1]) + 128), value)
    return value.replace("\\\\", "\\").replace("''", "'")


def _parse(text: str) -> list:
    """The values of one statement: numbers, strings, lists, references and (type, value) pairs."""
    result: list = []
    # The lists that are open, and the types in front of them.
    stack: list[tuple[list, str | None]] = []
    current = result
    word: str | None = None
    position = 0
    while match := _TOKEN.match(text, position):
        position = match.end()
        kind = match.lastgroup
        value = match[kind]
        if kind == "word":
            word = value.upper()
            continue
        if value == "(":
            stack.append((current, word))
            current, word = [], None
        elif value == ")":
            if not stack:
                raise ValueError("unbalanced brackets")
            parent, name = stack.pop()
            parent.append((name, current) if name else current)
            current = parent
        elif value == ",":
            pass
        elif kind == "ref":
            current.append(Ref(value))
        elif kind == "string":
            current.append(decode_text(value[1:-1]))
        elif kind == "enum":
            current.append(Enum(value.upper()))
        elif kind == "number":
            current.append(float(value))
        else:
            current.append(None)
    if stack or text[position:].strip():
        raise ValueError("unreadable STEP entity")
    return result


class StepText:
    """The entities of a STEP file. They are only read when somebody asks for them."""

    def __init__(self, text: str):
        if "/*" in text:
            text = _COMMENT.sub(lambda match: match[1] or " ", text)
        self._raw = {int(match[1]): match[2].strip() for match in _STATEMENT.finditer(text)}
        self._entities: dict[int, dict[str, list]] = {}

    @classmethod
    def read(cls, path: str | Path) -> "StepText":
        data = Path(path).read_bytes()
        try:
            return cls(data.decode("utf-8"))
        except UnicodeDecodeError:
            return cls(data.decode("latin-1"))

    @cached_property
    def _by_type(self) -> dict[str, list[int]]:
        result = defaultdict(list)
        for number, raw in self._raw.items():
            if raw.startswith("("):
                for name in _TYPE_BEFORE.findall(_STRINGS.sub("''", raw)):
                    result[name].append(number)
            else:
                result[raw.split("(", 1)[0].strip()].append(number)
        return result

    def types(self) -> list[str]:
        return list(self._by_type)

    def ids(self, *types: str) -> list[int]:
        return [number for name in types for number in self._by_type.get(name, ())]

    def raw(self, number: int) -> str:
        return self._raw.get(number, "")

    def entity(self, number: int | None) -> dict[str, list]:
        """The attributes by type. Most entities have one type; empty if there is no such entity."""
        if number is None or number not in self._raw:
            return {}
        known = self._entities.get(number)
        if known is None:
            values = _parse(self._raw[number])
            if len(values) == 1 and isinstance(values[0], list):
                values = values[0]
            known = {value[0]: value[1] for value in values if isinstance(value, tuple)}
            self._entities[number] = known
        return known
