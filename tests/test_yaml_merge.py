# -*- coding: utf-8 -*-
"""Tests for `<<:` templates.

PyYAML changed how it merges in 6.0.4 and again in 6.0.5, so the same harness
file loses or swaps fields depending on the installed version. The result here
has to be the same on all of them.
"""

import pytest

import wireviz.wireviz as wv
from wireviz.wv_errors import DuplicateKeyError
from wireviz.wv_yaml import safe_load

TEMPLATES = """
female: &female {type: Molex KK 254, subtype: female}
i2c: &i2c {pinlabels: [GND, SDA], subtype: i2c}
"""

both_modes = pytest.mark.parametrize("strict", [False, True])


def part(body, strict):
    return safe_load(TEMPLATES + "part:\n" + body, strict=strict)["part"]


@both_modes
def test_every_template_is_merged(strict):
    merged = part("  <<: *female\n  <<: *i2c\n", strict)
    assert merged["type"] == "Molex KK 254"
    assert merged["pinlabels"] == ["GND", "SDA"]


@both_modes
def test_later_template_wins(strict):
    assert part("  <<: *female\n  <<: *i2c\n", strict)["subtype"] == "i2c"
    assert part("  <<: *i2c\n  <<: *female\n", strict)["subtype"] == "female"


@both_modes
def test_first_template_in_a_list_wins(strict):
    # the order the YAML merge spec gives for a list
    assert part("  <<: [*female, *i2c]\n", strict)["subtype"] == "female"


@both_modes
def test_own_field_overrides_every_template(strict):
    merged = part("  subtype: male\n  <<: *female\n  <<: *i2c\n", strict)
    assert merged["subtype"] == "male"
    assert merged["type"] == "Molex KK 254"


@both_modes
def test_template_that_overrides_its_own_template(strict):
    data = safe_load(
        TEMPLATES
        + "library:\n  nested:\n    male: &male {<<: *female, subtype: male}\n"
        + "part: {<<: *male}\n",
        strict=strict,
    )
    assert data["part"] == {"type": "Molex KK 254", "subtype": "male"}
    assert data["library"]["nested"]["male"] == data["part"]


def test_strict_still_rejects_a_repeated_field_in_a_template():
    with pytest.raises(DuplicateKeyError):
        safe_load(
            "library:\n  nested: &n {type: A, type: B}\npart: {<<: *n}\n", strict=True
        )


@both_modes
def test_merging_something_other_than_a_mapping_is_an_error(strict):
    with pytest.raises(Exception, match="expected a mapping"):
        part("  <<: female\n", strict)
    with pytest.raises(Exception, match="expected a mapping"):
        part("  <<: [*female, female]\n", strict)


def test_bom_describes_a_part_built_from_two_templates():
    harness = wv.parse(
        """
templates:
  - &female {type: Molex KK 254, subtype: female}
  - &i2c {pinlabels: [GND, SDA]}
connectors:
  X1:
    <<: *female
    <<: *i2c
  X2: {pincount: 2}
cables:
  W1: {colors: [RD]}
connections:
  - [X1: [1], W1: [1], X2: [1]]
""",
        return_types="harness",
    )
    descriptions = [entry["description"] for entry in harness.bom()]
    assert "Connector, Molex KK 254, female, 2 pins" in descriptions
