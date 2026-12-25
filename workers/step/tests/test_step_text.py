import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "converter"))

from step_text import Enum, Ref, StepText, decode_text  # noqa: E402


def test_reads_simple_and_complex_entities() -> None:
    step = StepText(
        """DATA;
#1 = POINT('a;b (c)',(1.,-2.5E-1,3),$,*,.T.);
/* a comment with #9=POINT('no'); in it */
#2=( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
#3=MEASURE('it''s',LENGTH_MEASURE(0.02),#2,(#1,#2),()) ;
#4=TEXT('/* no comment */');
"""
    )
    assert step.entity(1) == {"POINT": ["a;b (c)", [1.0, -0.25, 3.0], None, None, "T"]}
    assert isinstance(step.entity(1)["POINT"][4], Enum)
    assert step.entity(2) == {
        "LENGTH_UNIT": [], "NAMED_UNIT": [None], "SI_UNIT": ["MILLI", "METRE"]
    }
    assert step.entity(3)["MEASURE"] == ["it's", ("LENGTH_MEASURE", [0.02]), 2, [1, 2], []]
    assert isinstance(step.entity(3)["MEASURE"][2], Ref)
    assert step.entity(4) == {"TEXT": ["/* no comment */"]}
    assert step.ids("SI_UNIT", "POINT") == [2, 1]
    # Neither the comment nor a reference to nowhere is an entity.
    assert step.entity(9) == {} == step.entity(None)


@pytest.mark.parametrize("text", ["POINT('a',(1.,2.)", "POINT)1.(", "POINT(?)"])
def test_refuses_what_it_cannot_read(text: str) -> None:
    with pytest.raises(ValueError):
        StepText(f"#1={text};").entity(1)


def test_a_file_that_ends_early_does_not_take_forever() -> None:
    step = StepText("#1=POINT('a',(1.,2.));\n#2=TEXT('never closed" + "x" * 200_000 + ";" * 50)
    assert step.ids("POINT") == [1]
    assert step.ids("TEXT") == []


def test_decodes_characters_beyond_ascii(tmp_path: Path) -> None:
    assert decode_text(r"\X2\2300\X0\ 12 \X2\00B10394\X0\ \X\B0 \S\D") == "⌀ 12 ±Δ ° Ä"
    assert decode_text(r"\X4\0001F600\X0\ C:\\parts") == "😀 C:\\parts"
    for encoding in ("utf-8", "latin-1"):
        path = tmp_path / f"{encoding}.stp"
        path.write_bytes("#1=TEXT('Größe');".encode(encoding))
        assert StepText.read(path).entity(1) == {"TEXT": ["Größe"]}
