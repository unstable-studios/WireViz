# -*- coding: utf-8 -*-
"""A wire between two pins of one connector, given by label."""

import wireviz.wireviz as wv


def test_both_ends_keep_their_own_pin():
    harness = wv.parse(
        """
connectors:
  X1: {pinlabels: [a, b, c]}
cables:
  W1: {wirecount: 1}
connections:
  - - X1: [a]
    - W1: [1]
    - X1: [b]
""",
        return_types="harness",
    )
    (connection,) = harness.cables["W1"].connections
    assert (connection.from_pin, connection.to_pin) == (1, 2)
    assert sorted(harness.connectors["X1"].visible_pins) == [1, 2]
