# -*- coding: utf-8 -*-
"""Tests for the wire fit checks (`fits`, `pins` and `od`)."""

import pytest
from click.testing import CliRunner

import wireviz.wireviz as wv
from wireviz.wv_cli import wireviz as cli
from wireviz.wv_errors import WireFitError
from wireviz.wv_fit import awg_area, standard_awg


def splice(fits, *wires):
    """One splice S that every given cable ends on."""
    cables = "\n".join(f"  W{i}: {{wirecount: 1, {w}}}" for i, w in enumerate(wires, 1))
    sets = "\n".join(
        f"  - - X: [{i}]\n    - W{i}: [1]\n    - S: [1]"
        for i, _ in enumerate(wires, 1)
    )
    return f"""
connectors:
  X: {{pincount: {len(wires)}}}
  S: {{style: simple, type: Splice, fits: {fits}}}
cables:
{cables}
connections:
{sets}
"""


def housing(parts, *wires, pinlabels="[A, B, C]"):
    """A 3-way connector H; cable Wn goes to pin n."""
    cables = "\n".join(f"  W{i}: {{wirecount: 1, {w}}}" for i, w in enumerate(wires, 1))
    sets = "\n".join(
        f"  - - X: [{i}]\n    - W{i}: [1]\n    - H: [{i}]"
        for i, _ in enumerate(wires, 1)
    )
    return f"""
connectors:
  X: {{pincount: 3}}
  H:
    pinlabels: {pinlabels}
    additional_components:
{parts}
cables:
{cables}
connections:
{sets}
"""


def misfits(yaml_str):
    try:
        wv.parse(yaml_str, return_types="harness", strict=True)
    except WireFitError as e:
        return [m.message for m in e.misfits]
    return []


AWG16, AWG14 = "gauge: 16 AWG", "gauge: 14 AWG"


def test_awg_area():
    assert awg_area(16) == pytest.approx(1.3087, abs=1e-3)
    assert awg_area(12) == pytest.approx(3.3088, abs=1e-3)
    assert awg_area(-1) == pytest.approx(67.43, abs=0.01)  # 2/0


@pytest.mark.parametrize(
    "mm2, awg", [(0.5, 20), (0.75, 18), (1, 18), (1.5, 16), (2.5, 14), (4, 12), (70, -1)]
)
def test_standard_awg(mm2, awg):
    assert standard_awg(mm2) == awg


def test_underfilled_splice_message():
    assert misfits(splice("{awg: 12-10}", AWG16, AWG16)) == [
        "S: takes 12-10 AWG (3.31-5.26 mm²); W1 + W2 total 2.62 mm², too small"
    ]


def test_overfilled_splice():
    (message,) = misfits(splice("{awg: 16-14}", AWG16, AWG16))
    assert message.endswith("W1 + W2 total 2.62 mm², too large")


def test_filled_splice_fits():
    assert misfits(splice("{awg: 12-10}", AWG16, AWG16, AWG16)) == []


@pytest.mark.parametrize(
    "fits, wire, verdict",
    [
        ("{awg: 18-16}", AWG16, None),
        ("{awg: 16-18}", AWG16, None),  # either order
        ("{awg: 18–16}", AWG16, None),  # en dash, as pasted from a datasheet
        ("{awg: 18-16}", AWG14, "too large"),
        ("{awg: 18-16}", "gauge: 20 AWG", "too small"),
        ("{awg: 16}", AWG16, None),
        ("{awg: 16}", AWG14, "too large"),
        ("{awg: 2-1/0}", "gauge: 1/0 AWG", None),
        ("{awg: 2-1/0}", "gauge: 2/0 AWG", "too large"),
        ("{awg: 18-16}", "{gauge: 16, gauge_unit: AWG}", None),
        ("{awg: 18-16}", "{gauge: 16.0, gauge_unit: AWG}", None),
        # 00 is another way to write 2/0
        ("{awg: 2/0}", "gauge: 00 AWG", None),
        ("{awg: 1/0}", "gauge: 0000 AWG", "too large"),
        ("{awg: '00'}", "gauge: 2/0 AWG", None),
        ("{awg: 2-000}", "gauge: 3/0 AWG", None),
        ("{mm2: 0.5-0.75}", "gauge: .75 mm2", None),
        ("{mm2: 0.5-1.0}", "gauge: 1.5 MM2", "too large"),
        # both ratings: each wire is held to the one in its own unit
        ("{awg: 18-16, mm2: 1.0-2.0}", "gauge: 18 AWG", None),
        ("{awg: 18-16, mm2: 1.0-2.0}", "gauge: 2 mm2", None),
        ("{awg: 18-16, mm2: 1.0-2.0}", "gauge: 0.75 mm2", "too small"),
        # only the other unit's rating: compared as standard sizes
        ("{mm2: 1.0-1.5}", "gauge: 18 AWG", None),
        ("{awg: 20-16}", "gauge: 1.5 mm2", None),
        ("{awg: 20-16}", "gauge: 2.5 mm2", "too large"),
        ("{mm2: 0-1.5}", "gauge: 28 AWG", None),  # no lower limit
        ("{awg: 40-16}", "gauge: 28 AWG", None),
        ("{awg: 2-4/0}", "gauge: 120 mm2", None),
        ("{awg: 2-4/0}", "gauge: 240 mm2", "too large"),
        ("{mm2: 150-240}", "gauge: 4/0 AWG", "too small"),
        # tolerance: 2 % either side
        ("{mm2: 1.0-2.0}", "gauge: 2.04", None),
        ("{mm2: 1.0-2.0}", "gauge: 2.05", "too large"),
        ("{mm2: 1.0-2.0}", "gauge: 0.98", None),
        ("{mm2: 1.0-2.0}", "gauge: 0.97", "too small"),
    ],
)
def test_one_wire(capsys, fits, wire, verdict):
    found = misfits(splice(fits, wire.strip("{}")))
    assert capsys.readouterr().out == ""  # nothing left unchecked
    assert [m.rsplit(", ", 1)[1] for m in found] == ([verdict] if verdict else [])


def test_mixed_units_use_the_area_rating():
    wires = (AWG16, "gauge: 1.5 mm2")
    assert misfits(splice("{awg: 16, mm2: 2.5-3.0}", *wires)) == []
    (message,) = misfits(splice("{awg: 12-10, mm2: 1.0-2.0}", *wires))
    assert message == "S: takes 1.0-2.0 mm²; W1 + W2 total 2.81 mm², too large"


def test_part_is_named_by_its_first_part_number():
    parts = "      - {type: Terminal, spn: S-9, fits: {awg: 18}}"
    assert misfits(housing(parts, AWG16))[0].startswith("H:1 (A): Terminal S-9 takes")


def test_seal_insulation():
    seal = '      - {type: Wire seal, mpn: "4550747", fits: {od: 2.2-3.0}}'
    ok = f"{AWG16}, od: 2.21"
    assert misfits(housing(seal, ok, ok, f"{AWG14}, od: 2.59 mm")) == []
    assert misfits(housing(seal, ok, f"{AWG16}, od: 1.85")) == [
        "H:2 (B): Wire seal 4550747 takes insulation 2.2-3.0 mm; W2 is 1.85 mm, too small"
    ]


@pytest.mark.parametrize("wires", [(f"{AWG16}, od: 2.3", AWG16), (AWG16, AWG16)])
def test_two_wires_in_one_seal(wires):
    assert misfits(splice("{od: 2.2-3.0}", *wires)) == [
        "S: takes one wire (insulation 2.2-3.0 mm); W1 + W2 share it"
    ]


TWO_TERMINALS = """
      - {type: Terminal, mpn: SMALL, pins: %s, fits: {awg: 18-16}}
      - {type: Terminal, mpn: LARGE, pins: %s, fits: {awg: 14-12}}
"""


@pytest.mark.parametrize("small, large", [("[1, 3]", "2"), ("[A, C]", "B")])
def test_pins_limit_a_part(small, large):
    parts = TWO_TERMINALS % (small, large)
    assert misfits(housing(parts, AWG16, AWG14, AWG16)) == []
    assert misfits(housing(parts, AWG16, AWG16, AWG16)) == [
        "H:2 (B): Terminal LARGE takes 14-12 AWG; W2 is 16 AWG, too small"
    ]


def test_pins_accept_a_range():
    parts = TWO_TERMINALS % ("1-2", "3")
    assert misfits(housing(parts, AWG16, AWG16, AWG14)) == []


def test_unknown_pin_is_an_error_even_without_fits():
    with pytest.raises(Exception, match="H:9 not found"):
        misfits(housing("      - {type: Terminal, pins: [9]}", AWG16))


def test_part_not_used_is_not_checked():
    parts = "      - {type: Wire seal - red, qty: 0, fits: {od: 1.2-2.1}}"
    assert misfits(housing(parts, f"{AWG16}, od: 2.21")) == []


def test_wire_with_both_ends_on_the_pin_counts_twice():
    yaml_str = """
connectors:
  S: {style: simple, fits: {awg: 12-10}}
cables:
  W1: {wirecount: 1, gauge: 16 AWG}
connections:
  - - S: [1]
    - W1: [1]
    - S: [1]
"""
    assert misfits(yaml_str)[0].endswith("W1 + W1 total 2.62 mm², too small")


def test_both_ends_still_count_when_the_wire_is_listed_again():
    yaml_str = """
connectors:
  S: {style: simple, fits: {awg: 16}}
  X: {pincount: 1}
cables:
  W1: {wirecount: 1, gauge: 16 AWG}
connections:
  - - S: [1]
    - W1: [1]
    - S: [1]
  - - S: [1]
    - W1: [1]
    - X: [1]
"""
    assert "W1 + W1 total" in misfits(yaml_str)[0]


def test_wire_end_listed_in_two_sets_counts_once():
    yaml_str = """
connectors:
  S: {style: simple, fits: {awg: 16}}
  X: {pincount: 2}
cables:
  W1: {wirecount: 1, gauge: 16 AWG}
connections:
  - - S: [1]
    - W1: [1]
    - X: [1]
  - - S: [1]
    - W1: [1]
    - X: [2]
"""
    assert misfits(yaml_str) == []


def test_wire_continuing_through_a_connector_counts_once():
    yaml_str = """
connectors:
  A: {pincount: 1}
  B: {pincount: 1, fits: {awg: 28}}
  C: {pincount: 1}
cables:
  W1: {wirecount: 1, gauge: 28 AWG}
connections:
  - - A: [1]
    - W1: [1]
    - B: [1]
  - - B: [1]
    - W1: [1]
    - C: [1]
"""
    assert misfits(yaml_str) == []


def test_loops_are_reported_as_unchecked(capsys):
    yaml_str = """
connectors:
  X: {pincount: 3, fits: {od: 2-3}, loops: [[1, 2]]}
  Y: {pincount: 3, loops: [[1, 2]]}
cables:
  W1: {wirecount: 3, od: 1.5}
connections:
  - - X: [1, 2, 3]
    - W1: [1, 2, 3]
    - Y: [1, 2, 3]
"""
    (message,) = misfits(yaml_str)  # pin 3 has no loop, so it is checked
    assert message.startswith("X:3: ")
    out = capsys.readouterr().out
    assert "loop" in out and "X:1, X:2\n" in out


def test_wires_of_a_multicore_cable_are_named():
    yaml_str = """
connectors:
  X: {pincount: 2}
  S: {style: simple, fits: {awg: 12-10}}
cables:
  W1: {wirecount: 2, gauge: 16 AWG}
connections:
  - - X: [1, 2]
    - W1: [1, 2]
    - S: [1, 1]
"""
    assert "W1:1 + W1:2 total" in misfits(yaml_str)[0]


def test_template_instances_are_each_checked():
    yaml_str = """
connectors:
  X: {pincount: 2}
  S:
    style: simple
    additional_components: [{type: Ferrule, pins: 1, fits: {awg: 18}}]
cables:
  W1: {wirecount: 2, gauge: 16 AWG}
connections:
  - - X: [1, 2]
    - W1: [1, 2]
    - S.
"""
    assert len(misfits(yaml_str)) == 2


@pytest.mark.parametrize(
    "wire, reason",
    [
        ("color: RD", "no usable gauge in AWG or mm²"),
        ("gauge: 3 furlongs", "no usable gauge in AWG or mm²"),
        ("gauge: 0", "no usable gauge in AWG or mm²"),
        # YAML reads this as the number 0, so it could be any of 1/0 to 4/0
        ("gauge: 0000, gauge_unit: AWG", "no usable gauge in AWG or mm²"),
    ],
)
def test_unknown_size_is_reported_not_guessed(capsys, wire, reason):
    assert misfits(splice("{awg: 12-10}", AWG16, wire)) == []
    out = capsys.readouterr().out
    assert reason in out and "W2" in out and "W1" not in out


def test_unknown_insulation_is_reported(capsys):
    assert misfits(splice("{awg: 16, od: 2.2-3.0}", AWG16)) == []
    out = capsys.readouterr().out
    assert "no od" in out and "W1" in out


def test_shield_has_no_known_size(capsys):
    yaml_str = """
connectors:
  X: {pincount: 2}
  S: {style: simple, fits: {awg: 16}}
cables:
  W1: {wirecount: 1, gauge: 16 AWG, shield: true}
connections:
  - - X: [1, 2]
    - W1: [1, s]
    - S: [1, 1]
"""
    assert misfits(yaml_str) == []
    assert "W1:s" in capsys.readouterr().out


def test_misfit_warns_without_strict(capsys):
    harness = wv.parse(splice("{awg: 12-10}", AWG16, AWG16), return_types="harness")
    assert "S" in harness.connectors
    assert "Warning: S: takes 12-10 AWG" in capsys.readouterr().out


def test_nothing_is_printed_for_unrated_parts(capsys):
    wv.parse(splice("null", AWG16, AWG16), return_types="harness", strict=True)
    assert capsys.readouterr().out == ""


def test_cli_strict_fails_before_writing(tmp_path):
    source = tmp_path / "h.yml"
    source.write_text(splice("{awg: 12-10}", AWG16, AWG16), encoding="utf-8")
    result = CliRunner().invoke(cli, ["--strict", "-f", "t", str(source)])
    assert result.exit_code != 0
    assert "S: takes 12-10 AWG" in result.output
    assert not list(tmp_path.glob("*.tsv"))
    result = CliRunner().invoke(cli, ["-f", "t", str(source)])
    assert result.exit_code == 0
    assert list(tmp_path.glob("*.tsv"))


@pytest.mark.parametrize(
    "fits, match",
    [
        ("{}", "awg, mm2 or od"),
        ("{gauge: 12-10}", "gauge"),
        ("12-10", "awg, mm2 or od"),
        ("{awg: large}", "awg"),
        ("{awg: 12-}", "awg"),
        ("{awg: 00}", "1/0"),  # YAML reads 0, 00 and 0000 all as the number 0
        ("{mm2: -1}", "mm2"),
        ("{od: 2.2-3.0 in}", "od"),
        ("{od: true}", "od"),
    ],
)
def test_bad_rating_names_the_connector(fits, match):
    with pytest.raises(Exception, match=match) as e:
        misfits(splice(fits, AWG16))
    assert "S" in str(e.value)


@pytest.mark.parametrize("od", ["0", "-1", "big", "true", "0.09 in", ".nan"])
def test_bad_od(od):
    with pytest.raises(Exception, match="W1.*od"):
        misfits(splice("{od: 2-3}", f"{AWG16}, od: {od}"))


@pytest.mark.parametrize("key", ["fits: {awg: 16}", "pins: [1]"])
def test_rating_on_a_cable_part_is_rejected(key):
    wire = f"{AWG16}, additional_components: [{{type: Ferrule, {key}}}]"
    with pytest.raises(Exception, match="W1.*connector"):
        misfits(splice("null", wire))


def test_ratings_do_not_change_the_bom():
    part = "      - {type: Terminal, mpn: T1%s}"
    plain = wv.parse(housing(part % "", AWG16), return_types="harness")
    rated = wv.parse(
        housing(part % ", pins: [1], fits: {awg: 16, od: 1-3}", f"{AWG16}, od: 2"),
        return_types="harness",
    )
    assert plain.bom() == rated.bom()
