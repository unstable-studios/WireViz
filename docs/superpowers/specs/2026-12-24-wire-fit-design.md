# Wire fit checks

Issue: [#51](https://github.com/unstable-studios/WireViz/issues/51). Approved 2026-12-24.

## Goal

A render reports wires that do not suit their terminal, seal or splice, so a wrong
part shows up in the YAML and not at the bench.

Not a goal: proving that wires physically go into a barrel. Conductor area passes
four 16 AWG wires in a 12-10 AWG barrel that is too tight to load.

## YAML

- `fits` on a connector (a splice is a connector) or on one of its additional
  components: any of `awg: 18-16`, `mm2: 1.0-2.0`, `od: 2.2-3.0` (insulation, mm).
- `pins` on an additional component: the cavities it is used in. Default: all.
- `od` on a cable: insulation diameter of each wire, in mm.
- None of these is drawn or added to the BOM; they are only for the check.
- `fits` and `pins` on a cable's additional component are an error: the check runs
  at connector pins, so they would be ignored.

## Rules

- Wires sharing a pin count by their total conductor area. A wire with both ends on
  one pin counts twice.
- AWG wires are checked against `awg` when given, others against `mm2`. With only
  the other rating, one wire is compared at the nearest even AWG and several by area.
- 2% tolerance, for rounding in datasheets.
- An `od` rating means one wire per cavity; two wires there is a misfit.
- A part with `qty: 0` is not checked. Neither is a part without `fits`.
- If a rated pin has a wire with no usable gauge or no `od`, a warning names the wire.
  A rated pin with a loop is not checked, and a warning names the pin.

## Result

A misfit is a warning, and an error (`WireFitError`, before any output is written)
under `--strict`.

## Approaches

- **Ratings on the parts, checked in `parse()` (chosen).** One place states a rating,
  next to the part number it belongs to, and `--strict` already guards that path.
- A separate parts library file: needed only if ratings are shared between projects,
  and YAML templates already do that.
- A check in each consuming project: every project would repeat the rules.

The area, tolerance and unit rules are ported from
[Twisted Builds Harness Designer](https://github.com/twisted-builds-llc/Twisted_Builds_Harness_Designer/blob/v0.1.3/src/core/calc/PartFit.cpp)
(GPL-3.0-or-later).
