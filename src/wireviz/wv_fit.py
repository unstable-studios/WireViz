# -*- coding: utf-8 -*-
"""Check that wires suit the terminals, seals and splices they go into.

The area, tolerance and unit rules are ported from Twisted Builds Harness Designer
(src/core/calc/PartFit.cpp, GPL-3.0-or-later):
https://github.com/twisted-builds-llc/Twisted_Builds_Harness_Designer
"""

import math
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from wireviz.wv_helper import expand

if TYPE_CHECKING:
    from wireviz.DataClasses import Cable, Connector
    from wireviz.Harness import Harness

Range = Tuple[float, float]  # smallest and largest accepted value

TOLERANCE = 0.02  # datasheets round, e.g. 0.5 mm² for 20 AWG (0.518 mm²)

_AWG = r"\d+/0|\d+"
_MM = r"\d+(?:\.\d+)?"


def _awg_number(text: str) -> int:
    """Return the gauge number, where 1/0 is 0, 2/0 is -1, and so on."""
    return 1 - int(text[:-2]) if text.endswith("/0") else int(text)


def awg_area(number: int) -> float:
    """Return the conductor area in mm²."""
    diameter = 0.127 * 92 ** ((36 - number) / 39)
    return math.pi * diameter**2 / 4


def standard_awg(mm2: float) -> int:
    """Return the usual AWG equivalent: the nearest even size by area ratio."""
    sizes = [-3, -2, -1, *range(0, 41, 2)]
    return min(sizes, key=lambda n: abs(math.log(awg_area(n) / mm2)))


def _parse_range(key: str, value: Any, number: str) -> Optional[Tuple[str, str]]:
    if value is None:
        return None
    match = re.fullmatch(rf"\s*({number})\s*(?:[-–]\s*({number})\s*)?", str(value))
    if not match:
        raise ValueError(
            f"{key} must be a size or a range such as "
            f"{'18-16' if key == 'awg' else '1.0-2.0'}, not {value!r}"
        )
    return match[1], match[2] or match[1]


def parse_od(value: Any) -> Optional[float]:
    """Return a wire's insulation diameter in mm."""
    if value is None:
        return None
    match = re.fullmatch(rf"\s*({_MM})\s*(?:mm\s*)?", str(value))
    if not match or float(match[1]) == 0:
        raise ValueError(f"od must be a diameter in mm, not {value!r}")
    return float(match[1])


@dataclass
class Fits:
    """The wire a part accepts, as its datasheet states it."""

    awg: Any = None
    mm2: Any = None  # conductor area
    od: Any = None  # insulation diameter in mm

    def __post_init__(self) -> None:
        if self.awg is None and self.mm2 is None and self.od is None:
            raise ValueError("fits needs at least one of awg, mm2 or od")
        awg = _parse_range("awg", self.awg, _AWG)
        mm2 = _parse_range("mm2", self.mm2, _MM)
        od = _parse_range("od", self.od, _MM)
        self.awg_range = awg and _ordered(awg_area(_awg_number(n)) for n in awg)
        self.mm2_range = mm2 and _ordered(float(n) for n in mm2)
        self.od_range = od and _ordered(float(n) for n in od)

    @classmethod
    def parse(cls, value: Any) -> Optional["Fits"]:
        if value is None or isinstance(value, cls):
            return value
        if not isinstance(value, dict):
            raise ValueError(f"fits must give awg, mm2 or od, not {value!r}")
        unknown = [str(key) for key in value if key not in ("awg", "mm2", "od")]
        if unknown:
            raise ValueError(f"fits takes awg, mm2 or od, not {', '.join(unknown)}")
        return cls(**value)


def _ordered(bounds) -> Range:
    low, high = sorted(bounds)
    return low, high


@dataclass
class Misfit:
    connector: str
    pin: Any
    part: Optional[str]  # None when the rating is on the connector itself
    wires: List[str]
    message: str


@dataclass(frozen=True)
class _Wire:
    name: str
    size: str  # as given, e.g. "16 AWG"
    area: Optional[float]  # mm²; None if there is no usable gauge
    is_awg: bool
    od: Optional[float]


def _wire(cable: "Cable", port: Any) -> _Wire:
    text = str(cable.gauge)
    unit = str(cable.gauge_unit)
    is_awg = unit.upper() == "AWG"
    area = None
    if is_awg and re.fullmatch(_AWG, text):
        area = awg_area(_awg_number(text))
    elif unit in ("mm²", "mm2") and re.fullmatch(_MM, text):
        area = float(text) or None
    # the shield is not one of the insulated wires that gauge and od describe
    if port == "s":
        return _Wire(f"{cable.name}:s", "", None, False, None)
    name = cable.name if cable.wirecount == 1 else f"{cable.name}:{port}"
    return _Wire(name, f"{text} {unit}", area, is_awg, cable.od)


def _verdict(value: float, accepted: Range) -> Optional[str]:
    if value < accepted[0] * (1 - TOLERANCE):
        return "too small"
    if value > accepted[1] * (1 + TOLERANCE):
        return "too large"
    return None


def _size_problem(fits: Fits, wires: List[_Wire]) -> Optional[str]:
    """Compare with the rating in the wires' own unit, or the only one there is."""
    all_awg = all(wire.is_awg for wire in wires)
    use_awg = bool(fits.awg_range) and (all_awg or not fits.mm2_range)
    accepted = fits.awg_range if use_awg else fits.mm2_range
    rating = f"{fits.awg} AWG" if use_awg else f"{fits.mm2} mm²"
    total = sum(wire.area for wire in wires)

    if len(wires) > 1:
        verdict = _verdict(total, accepted)
        if use_awg:
            low, high = (f"{area:.2f}" for area in accepted)
            rating += f" ({low if low == high else f'{low}-{high}'} mm²)"
        names = " + ".join(wire.name for wire in wires)
        return verdict and f"takes {rating}; {names} total {total:.2f} mm², {verdict}"

    if all_awg and not use_awg:
        accepted = tuple(area and awg_area(standard_awg(area)) for area in accepted)
    elif use_awg and not all_awg:
        total = awg_area(standard_awg(total))
    verdict = _verdict(total, accepted)
    return verdict and f"takes {rating}; {wires[0].name} is {wires[0].size}, {verdict}"


def _od_problem(fits: Fits, wires: List[_Wire]) -> Optional[str]:
    if len(wires) > 1:
        names = " + ".join(wire.name for wire in wires)
        return f"takes one wire (insulation {fits.od} mm); {names} share it"
    verdict = _verdict(wires[0].od, fits.od_range)
    return verdict and (
        f"takes insulation {fits.od} mm; "
        f"{wires[0].name} is {wires[0].od:g} mm, {verdict}"
    )


def _wires_by_pin(harness: "Harness") -> Dict[Tuple[str, Any], List[_Wire]]:
    # Keyed by wire end: one end can appear in several connection sets, and a
    # wire with both ends on one pin puts two conductors there.
    ends: Dict[Tuple[str, Any], Dict[Tuple[str, Any, str], _Wire]] = {}
    for cable in harness.cables.values():
        for c in cable.connections:
            for end, name, pin in (
                ("from", c.from_name, c.from_pin),
                ("to", c.to_name, c.to_pin),
            ):
                if name in harness.connectors:
                    landed = ends.setdefault((name, pin), {})
                    landed[cable.name, c.via_port, end] = _wire(cable, c.via_port)
    return {place: list(landed.values()) for place, landed in ends.items()}


def _rated_parts(connector: "Connector") -> List[Tuple[Optional[str], Fits, List]]:
    """Return the name, rating and pins of the connector and its rated parts."""
    rated = [(None, connector.fits, connector.pins)] if connector.fits else []
    for part in connector.additional_components:
        pins = connector.pins
        if part.pins is not None:
            pins = [connector.resolve_pin(pin) for pin in expand(part.pins)]
        if part.fits and part.qty != 0:
            number = part.mpn or part.pn or part.spn
            name = " ".join(f"{part.type} {number or ''}".split())
            rated.append((name, part.fits, pins))
    return rated


def check(harness: "Harness") -> Tuple[List[Misfit], List[str]]:
    """Return the misfits, and a note for each kind of data that was missing."""
    misfits = []
    no_size: Dict[str, None] = {}  # used as ordered sets
    no_od: Dict[str, None] = {}
    wires_by_pin = _wires_by_pin(harness)

    for connector in harness.connectors.values():
        for part, fits, pins in _rated_parts(connector):
            for pin in connector.pins:
                wires = wires_by_pin.get((connector.name, pin))
                if not wires or pin not in pins:
                    continue
                problems = []
                if fits.awg_range or fits.mm2_range:
                    unknown = [wire.name for wire in wires if wire.area is None]
                    no_size.update(dict.fromkeys(unknown))
                    if not unknown:
                        problems.append(_size_problem(fits, wires))
                if fits.od_range:
                    if len(wires) == 1 and wires[0].od is None:
                        no_od[wires[0].name] = None
                    else:
                        problems.append(_od_problem(fits, wires))
                for problem in filter(None, problems):
                    where = f"{_place(connector, pin)}: {f'{part} ' if part else ''}"
                    names = [wire.name for wire in wires]
                    misfits.append(
                        Misfit(connector.name, pin, part, names, where + problem)
                    )

    notes = []
    if no_size:
        notes.append(
            "Wire size was not checked where these wires land, because they have "
            f"no gauge in AWG or mm²: {', '.join(no_size)}"
        )
    if no_od:
        notes.append(
            "Insulation was not checked for these wires, because they have "
            f"no od: {', '.join(no_od)}"
        )
    return misfits, notes


def _place(connector: "Connector", pin: Any) -> str:
    if connector.pincount == 1:
        return connector.name
    index = connector.pins.index(pin)
    label = connector.pinlabels[index] if index < len(connector.pinlabels) else None
    return f"{connector.name}:{pin}" + (f" ({label})" if label else "")
