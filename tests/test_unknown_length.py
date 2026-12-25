# -*- coding: utf-8 -*-
"""Tests for cables that have no length.

A length nobody entered is unknown, not zero. Reported as zero it reads as a
measurement, shortens the total of every wire it is grouped with, and removes
parts whose quantity derives from it.
"""

import pytest

import wireviz.wireviz as wv
from wireviz.wv_bom import bom_list
from wireviz.wv_sheets import prepare

CONNECTORS = """
connectors:
  X1: {pincount: 2}
  X2: {pincount: 2}
"""

CONNECTIONS = """
connections:
  - [X1: [1], W1: [1], X2: [1]]
  - [X1: [2], W2: [1], X2: [2]]
"""


def harness_with(w1, w2="{colors: [BK]}"):
    return wv.parse(
        CONNECTORS + f"cables:\n  W1: {w1}\n  W2: {w2}\n" + CONNECTIONS,
        return_types="harness",
    )


def quantities(harness, word):
    """(qty, designators) as printed, for each BOM row whose description has word."""
    header, *rows = bom_list(harness.bom())
    description, qty, designators = map(
        header.index, ("Description", "Qty", "Designators")
    )
    return [(r[qty], r[designators]) for r in rows if word in r[description]]


def test_missing_length_is_not_reported_as_zero():
    harness = harness_with("{colors: [RD], category: bundle}")
    assert quantities(harness, "Wire, RD") == [("?", "W1")]


@pytest.mark.parametrize("category", ["", ", category: bundle"])
def test_missing_length_does_not_join_a_known_total(category):
    harness = harness_with(
        f"{{colors: [RD], length: 0.4{category}}}", f"{{colors: [RD]{category}}}"
    )
    word = "Wire" if category else "Cable"
    assert quantities(harness, word) == [("0.4", "W1"), ("?", "W2")]


def test_known_lengths_still_add_up():
    harness = harness_with("{colors: [RD], length: 0.4}", "{colors: [RD], length: 0.2}")
    assert quantities(harness, "Cable") == [("0.6", "W1, W2")]


def test_an_entered_zero_stays_zero():
    harness = harness_with("{colors: [RD], length: 0}", "{colors: [RD]}")
    assert quantities(harness, "Cable") == [("0", "W1"), ("?", "W2")]


@pytest.mark.parametrize("multiplier", ["length", "total_length"])
def test_part_measured_by_a_missing_length_stays_in_the_bom(multiplier):
    harness = harness_with(
        "{colors: [RD], additional_components: "
        f"[{{type: Sleeve, unit: m, qty_multiplier: {multiplier}}}]}}"
    )
    assert quantities(harness, "Sleeve") == [("?", "W1")]


@pytest.mark.parametrize("mini_bom_mode", ["true", "false"])
def test_part_measured_by_a_missing_length_stays_in_the_diagram(mini_bom_mode):
    harness = wv.parse(
        CONNECTORS
        + f"options: {{mini_bom_mode: {mini_bom_mode}}}\n"
        + """
cables:
  W1:
    colors: [RD]
    additional_components: [{type: Sleeve, unit: m, qty_multiplier: length}]
  W2:
    colors: [RD]
    length: 2
    additional_components: [{type: Sleeve, unit: m, qty_multiplier: length}]
"""
        + CONNECTIONS,
        return_types="harness",
    )
    source = harness.create_graph().source
    ids = {
        entry["designators"][0]: entry["id"]
        for entry in harness.bom()
        if "Sleeve" in entry["description"]
    }
    if mini_bom_mode == "true":
        # each row points at its own BOM line, not at the other cable's
        assert f"? m x #{ids['W1']} (Sleeve)" in source
        assert f"2 m x #{ids['W2']} (Sleeve)" in source
    else:
        assert "? m x Sleeve" in source
        assert "2 m x Sleeve" in source


def test_part_that_multiplies_to_zero_is_still_left_out():
    harness = harness_with(
        "{colors: [RD], length: 0, additional_components: "
        "[{type: Sleeve, unit: m, qty_multiplier: length}]}"
    )
    assert quantities(harness, "Sleeve") == []


def test_missing_length_is_not_drawn_on_the_cable():
    source = harness_with("{colors: [RD]}").create_graph().source
    assert "None" not in source
    assert "? m" not in source


def test_strict_accepts_a_missing_length():
    wv.parse(
        CONNECTORS
        + "cables:\n  W1: {colors: [RD]}\n  W2: {colors: [RD]}\n"
        + CONNECTIONS,
        return_types="harness",
        strict=True,
    )


def test_part_quantity_counts_every_wire_and_every_piece():
    harness = harness_with(
        "{colors: [RD, BK], length: 0.5, additional_components: "
        "[{type: Sleeve, unit: m, qty: 2, qty_multiplier: total_length}]}"
    )
    assert quantities(harness, "Sleeve") == [("2", "W1")]


def test_part_that_multiplies_to_zero_is_left_out_of_the_diagram():
    source = (
        harness_with(
            "{colors: [RD], length: 0, additional_components: "
            "[{type: Sleeve, unit: m, qty_multiplier: length}]}"
        )
        .create_graph()
        .source
    )
    assert "Sleeve" not in source


def test_negative_length_is_not_drawn_on_the_cable():
    source = harness_with("{colors: [RD], length: -1}").create_graph().source
    assert "-1 m" not in source


def test_sheet_diagrams_use_the_ids_of_the_published_bom():
    harness = wv.parse(
        """
connectors:
  X1: {pincount: 1}
  X2: {pincount: 1}
  X3: {pincount: 1}
cables:
  W1:
    colors: [RD]
    length: 0.4
    additional_components: [{type: Sleeve, unit: m, qty_multiplier: length}]
  W2:
    colors: [RD]
    additional_components: [{type: Sleeve, unit: m, qty_multiplier: length}]
connections:
  - [X1: [1], W1: [1], X2: [1]]
  - [X2: [1], W2: [1], X3: [1]]
""",
        return_types="harness",
    )
    ids = {
        entry["designators"][0]: entry["id"]
        for entry in harness.bom()
        if "Sleeve" in entry["description"]
    }
    subs = prepare(harness, {"one": ["X1", "W1", "X2"], "two": ["W2", "X3"]})
    assert f"0.4 m x #{ids['W1']} (Sleeve)" in subs["one"].create_graph().source
    assert f"? m x #{ids['W2']} (Sleeve)" in subs["two"].create_graph().source
