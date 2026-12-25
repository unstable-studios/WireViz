# -*- coding: utf-8 -*-

import re
from collections import Counter
from dataclasses import dataclass
from itertools import zip_longest
from pathlib import Path
from typing import Any, List, Tuple, Union

from graphviz import Graph
from wireviz import APP_NAME, APP_URL, __version__, wv_colors
from wireviz.DataClasses import (
    Cable,
    Connector,
    MateComponent,
    MatePin,
    Metadata,
    Options,
    Side,
    Tweak,
)
from wireviz.svgembed import embed_svg_images, embed_svg_images_file
from wireviz.wv_bom import (
    HEADER_MPN,
    HEADER_PN,
    HEADER_SPN,
    bom_list,
    component_table_entry,
    generate_bom,
    get_additional_component_table,
    pn_info_string,
)
from wireviz.wv_colors import get_color_hex, translate_color
from wireviz.wv_gv_html import (
    html_bgcolor,
    html_bgcolor_attr,
    html_caption,
    html_colorbar,
    html_image,
    html_line_breaks,
    nested_html_table,
    remove_links,
)
from wireviz.wv_helper import (
    awg_equiv,
    file_write_text,
    flatten2d,
    is_arrow,
    mm2_equiv,
    tuplelist2tsv,
    wrap_text,
)
from wireviz.wv_html import generate_html_output
from wireviz.wv_ortho import orthogonalize

OLD_CONNECTOR_ATTR = {
    "pinout": "was renamed to 'pinlabels' in v0.2",
    "pinnumbers": "was renamed to 'pins' in v0.2",
    "autogenerate": "is replaced with new syntax in v0.4",
}


def check_old(node: str, old_attr: dict, args: dict) -> None:
    """Raise exception for any outdated attributes in args."""
    for attr, descr in old_attr.items():
        if attr in args:
            raise ValueError(f"'{attr}' in {node}: '{attr}' {descr}")


def gv_class(*tokens: Any) -> dict:
    """A GraphViz `class` attribute passed through to SVG output.

    GraphViz appends it to the default `node`/`edge` class of the SVG group,
    where the HTML template's interactivity script (net highlighting, BOM
    linkage) picks it up. Tokens are sanitized to valid CSS class names.
    The attribute is inert in every other output format.
    """
    return {
        "class": " ".join(re.sub(r"[^A-Za-z0-9_-]", "_", str(t)) for t in tokens)
    }


@dataclass
class Harness:
    metadata: Metadata
    options: Options
    tweak: Tweak

    def __post_init__(self):
        self.connectors = {}
        self.cables = {}
        self.mates = []
        self._bom = []  # Internal Cache for generated bom
        self.additional_bom_items = []

    def add_connector(self, name: str, *args, **kwargs) -> None:
        check_old(f"Connector '{name}'", OLD_CONNECTOR_ATTR, kwargs)
        self.connectors[name] = Connector(name, *args, **kwargs)

    def add_cable(self, name: str, *args, **kwargs) -> None:
        self.cables[name] = Cable(name, *args, **kwargs)

    def add_mate_pin(self, from_name, from_pin, to_name, to_pin, arrow_type) -> None:
        self.mates.append(MatePin(from_name, from_pin, to_name, to_pin, arrow_type))
        self.connectors[from_name].activate_pin(from_pin, Side.RIGHT)
        self.connectors[to_name].activate_pin(to_pin, Side.LEFT)

    def add_mate_component(self, from_name, to_name, arrow_type) -> None:
        self.mates.append(MateComponent(from_name, to_name, arrow_type))

    def add_bom_item(self, item: dict) -> None:
        self.additional_bom_items.append(item)

    def connect(
        self,
        from_name: str,
        from_pin: (int, str),
        via_name: str,
        via_wire: (int, str),
        to_name: str,
        to_pin: (int, str),
    ) -> None:
        # check from and to connectors
        for name, pin in zip([from_name, to_name], [from_pin, to_pin]):
            if name is not None and name in self.connectors:
                connector = self.connectors[name]
                # check if provided name is ambiguous
                if pin in connector.pins and pin in connector.pinlabels:
                    if connector.pins.index(pin) != connector.pinlabels.index(pin):
                        raise Exception(
                            f"{name}:{pin} is defined both in pinlabels and pins, for different pins."
                        )
                    # TODO: Maybe issue a warning if present in both lists but referencing the same pin?
                if pin in connector.pinlabels:
                    if connector.pinlabels.count(pin) > 1:
                        raise Exception(f"{name}:{pin} is defined more than once.")
                    index = connector.pinlabels.index(pin)
                    pin = connector.pins[index]  # map pin name to pin number
                    if name == from_name:
                        from_pin = pin
                    if name == to_name:
                        to_pin = pin
                if not pin in connector.pins:
                    raise Exception(f"{name}:{pin} not found.")

        # check via cable
        if via_name in self.cables:
            cable = self.cables[via_name]
            # check if provided name is ambiguous
            if via_wire in cable.colors and via_wire in cable.wirelabels:
                if cable.colors.index(via_wire) != cable.wirelabels.index(via_wire):
                    raise Exception(
                        f"{via_name}:{via_wire} is defined both in colors and wirelabels, for different wires."
                    )
                # TODO: Maybe issue a warning if present in both lists but referencing the same wire?
            if via_wire in cable.colors:
                if cable.colors.count(via_wire) > 1:
                    raise Exception(
                        f"{via_name}:{via_wire} is used for more than one wire."
                    )
                # list index starts at 0, wire IDs start at 1
                via_wire = cable.colors.index(via_wire) + 1
            elif via_wire in cable.wirelabels:
                if cable.wirelabels.count(via_wire) > 1:
                    raise Exception(
                        f"{via_name}:{via_wire} is used for more than one wire."
                    )
                via_wire = (
                    cable.wirelabels.index(via_wire) + 1
                )  # list index starts at 0, wire IDs start at 1

        # perform the actual connection
        self.cables[via_name].connect(from_name, from_pin, via_wire, to_name, to_pin)
        if from_name in self.connectors:
            self.connectors[from_name].activate_pin(from_pin, Side.RIGHT)
        if to_name in self.connectors:
            self.connectors[to_name].activate_pin(to_pin, Side.LEFT)

    def _pin_strip_tb(self, connector: Connector) -> List[str]:
        """Transposed pin table for top-to-bottom layouts.

        Pins run horizontally: incoming ports (p{n}l) sit on the top edge,
        outgoing ports (p{n}r) on the bottom edge, so edges attach on the
        faces the graph actually flows through. One column per pin; rows
        (ports/labels/colors) are emitted only when used, mirroring the
        left-to-right cell kinds.
        """
        visible = [
            (pinindex, pinname, pinlabel, pincolor)
            for pinindex, (pinname, pinlabel, pincolor) in enumerate(
                zip_longest(connector.pins, connector.pinlabels, connector.pincolors)
            )
            if not (
                connector.hide_disconnected_pins
                and not connector.visible_pins.get(pinname, False)
            )
        ]
        if not visible:
            return ["<!-- all pins hidden -->"]  # Avoid Graphviz error

        strip = ['<table border="0" cellspacing="0" cellpadding="3" cellborder="1">']
        if connector.ports_left:
            cells = "".join(
                f'<td port="p{pinindex+1}l">{pinname}</td>'
                for pinindex, pinname, _, _ in visible
            )
            strip.append(f"   <tr>{cells}</tr>")
        if any(pinlabel for _, _, pinlabel, _ in visible):
            cells = "".join(
                f'<td>{pinlabel if pinlabel else ""}</td>'
                for _, _, pinlabel, _ in visible
            )
            strip.append(f"   <tr>{cells}</tr>")
        if connector.pincolors and any(
            pincolor in wv_colors._color_hex.keys() for _, _, _, pincolor in visible
        ):
            text_cells = []
            swatch_cells = []
            for _, _, _, pincolor in visible:
                if pincolor in wv_colors._color_hex.keys():
                    # fmt: off
                    text_cells.append(f'<td sides="tlr">{translate_color(pincolor, self.options.color_mode)}</td>')
                    swatch_cells.append(
                        '<td sides="blr"><table border="0" cellborder="1"><tr>'
                        f'<td bgcolor="{wv_colors.translate_color(pincolor, "HEX")}" width="8" height="8" fixedsize="true"></td>'
                        "</tr></table></td>"
                    )
                    # fmt: on
                else:
                    text_cells.append('<td rowspan="2"></td>')
            strip.append(f"   <tr>{''.join(text_cells)}</tr>")
            strip.append(f"   <tr>{''.join(swatch_cells)}</tr>")
        elif connector.pincolors:
            # no recognized color: a lone swatch row would be an empty <tr>,
            # which GraphViz's HTML parser rejects; emit one empty row of
            # cells instead (the LR equivalent of its empty colspan cells)
            strip.append(f"   <tr>{'<td></td>' * len(visible)}</tr>")
        if connector.ports_right:
            cells = "".join(
                f'<td port="p{pinindex+1}r">{pinname}</td>'
                for pinindex, pinname, _, _ in visible
            )
            strip.append(f"   <tr>{cells}</tr>")
        strip.append("  </table>")
        return strip

    def _wire_strip_tb(self, cable: Cable, pad: bool) -> List[str]:
        """Transposed wire table for top-to-bottom layouts.

        One label column and one stripe column per wire. The stripe cell is
        the wire's port; its colour bands are vertical strips that stretch to
        the full strip height, so the parallel-edge colours land flush on
        both the top and bottom node faces.
        """
        strip = ['<table border="0" cellspacing="0" cellborder="0">', "   <tr>"]
        strip.append("    <td>&nbsp;</td>")  # spacer

        for i, (connection_color, wirelabel) in self._wire_display_rows(cable):
            wireinfo = []
            if cable.show_wirenumbers:
                wireinfo.append(str(i))
            colorstr = wv_colors.translate_color(
                connection_color, self.options.color_mode
            )
            if colorstr:
                wireinfo.append(colorstr)
            if cable.wirelabels:
                wireinfo.append(wirelabel if wirelabel is not None else "")

            label_rows = [
                f"<td><!-- {i}_in --></td>",
                f'     <td>{":".join(wireinfo)}</td>',
                f"<td><!-- {i}_out --></td>",
            ]
            # for bundles, individual wires can have part information
            if cable.category == "bundle":
                wireidentification = []
                if isinstance(cable.pn, list):
                    wireidentification.append(
                        pn_info_string(HEADER_PN, None, remove_links(cable.pn[i - 1]))
                    )
                manufacturer_info = pn_info_string(
                    HEADER_MPN,
                    (
                        cable.manufacturer[i - 1]
                        if isinstance(cable.manufacturer, list)
                        else None
                    ),
                    cable.mpn[i - 1] if isinstance(cable.mpn, list) else None,
                )
                supplier_info = pn_info_string(
                    HEADER_SPN,
                    (
                        cable.supplier[i - 1]
                        if isinstance(cable.supplier, list)
                        else None
                    ),
                    cable.spn[i - 1] if isinstance(cable.spn, list) else None,
                )
                if manufacturer_info:
                    wireidentification.append(html_line_breaks(manufacturer_info))
                if supplier_info:
                    wireidentification.append(html_line_breaks(supplier_info))
                for attrib in wireidentification:
                    label_rows.append(f"<td>{attrib}</td>")

            strip.append('    <td><table border="0" cellspacing="0" cellborder="0">')
            for cell in label_rows:
                strip.append(f"     <tr>{cell}</tr>")
            strip.append("    </table></td>")

            # fmt: off
            bgcolors = ['#000000'] + get_color_hex(connection_color, pad=pad) + ['#000000']
            stripe_width = f"{self.options.wire_thickness:g}"
            strip.append(f'    <td port="w{i}" cellpadding="0" width="{self.options.wire_thickness * len(bgcolors):g}">')
            strip.append('     <table cellspacing="0" cellborder="0" border="0"><tr>')
            for bgcolor in bgcolors:
                # cellpadding="0" so the width is honored exactly: GraphViz's
                # default padding of 2 inflates each empty stripe cell to 4pt,
                # doubling the bar relative to the wire edges it must meet
                strip.append(f'      <td width="{stripe_width}" cellpadding="0" bgcolor="{bgcolor if bgcolor != "" else wv_colors.default_color}" border="0"></td>')
            strip.append("     </tr></table>")
            strip.append("    </td>")
            # fmt: on

        if cable.shield:
            strip.append('    <td><table border="0" cellspacing="0" cellborder="0">')
            strip.append("     <tr><td><!-- s_in --></td></tr>")
            strip.append("     <tr><td>Shield</td></tr>")
            strip.append("     <tr><td><!-- s_out --></td></tr>")
            strip.append("    </table></td>")
            if isinstance(cable.shield, str):
                # shield is shown with specified color and black borders
                shield_color_hex = wv_colors.get_color_hex(cable.shield)[0]
                attributes = (
                    f'width="{3 * self.options.wire_thickness:g}" bgcolor="{shield_color_hex}" border="2" sides="lr"'
                )
                if self.options.shield_style == "dashed":
                    attributes += ' style="dashed"'
            elif self.options.shield_style == "dashed":
                # HTML-like labels cannot dash a filled cell, so the
                # dashed strip is drawn as dashed left/right cell borders
                attributes = (
                    f'width="{self.options.wire_thickness:g}" border="1" sides="lr" style="dashed"'
                )
            else:
                # shield is shown as a thin black wire
                attributes = f'width="{self.options.wire_thickness:g}" bgcolor="#000000" border="0"'
            # fmt: off
            strip.append(f'    <td cellpadding="0" {attributes} port="ws"></td>')
            # fmt: on

        strip.append("    <td>&nbsp;</td>")  # spacer
        strip.append("   </tr>")
        strip.append("  </table>")
        return strip

    @staticmethod
    def _tb_wrapper(info_html: str, strip_marker: str, bgcolor_attr: str) -> List[str]:
        """Node label for top-to-bottom layouts: info beside the strip.

        The pin/wire strip must span the node's full height so its ports
        touch the top and bottom node faces; stacking the component info
        above it (as in left-to-right layouts) would leave the ports
        interior and route edges across the info block.
        """
        return [
            f'<table border="0" cellspacing="0" cellpadding="0"{bgcolor_attr}><tr>',
            ' <td valign="middle">',
            info_html,
            " </td>",
            " <td>",
            f"  {strip_marker}",
            " </td>",
            "</tr></table>",
        ]
    def _wire_display_rows(self, cable: Cable) -> List[Tuple[int, Tuple[Any, Any]]]:
        """Wire rows of a cable node in display order.

        Each entry is (wire number, (color, wirelabel)). By default rows
        appear in wire-number order. Under ``sort_wires: by_pin`` they are
        ordered to match the pin positions the wires connect to, so the
        edges between connectors and the cable do not cross in the drawing.
        Connector pins and cable wire rows are fixed HTML-table ports that
        GraphViz cannot reorder; permuting the display order of the rows is
        the only way to remove these crossings. Wires without any
        connection keep wire-number order after the sorted ones.
        """
        rows = list(enumerate(zip_longest(cable.colors, cable.wirelabels), 1))
        if self.options.sort_wires != "by_pin":
            return rows

        # Barycenter heuristic: each wire's key is the mean of its endpoint
        # pin positions on both sides. When both sides list pins in the same
        # non-pin order (connection sets written against pin order), sorting
        # straightens both sides at once. When only one side mismatches, all
        # keys tie and the stable sort leaves the rows untouched -- that
        # single crossing is unavoidable, so it is left where it is.
        connector_order = {Side.LEFT: [], Side.RIGHT: []}

        def position(side, name, pin):
            connector = self.connectors.get(name)
            if connector is None or pin not in connector.pins:
                return None
            # Use the pin's *rendered* position: hidden disconnected pins do
            # not produce a row, so indexing the full pins list would sort
            # against positions that do not exist in the drawing.
            pins = connector.pins
            if connector.hide_disconnected_pins:
                pins = [p for p in pins if connector.visible_pins.get(p, False)]
                if pin not in pins:
                    return None
            if name not in connector_order[side]:
                connector_order[side].append(name)
            # Stack connectors of one side above each other, in
            # first-connection order, pins within each connector in pin
            # order, normalized so every connector spans one unit.
            return connector_order[side].index(name) + pins.index(pin) / len(pins)

        positions = {}  # wire number -> list of endpoint positions
        for connection in cable.connections:
            if not isinstance(connection.via_port, int):
                continue  # shield: rendered separately, below the wire rows
            for side, name, pin in (
                (Side.LEFT, connection.from_name, connection.from_pin),
                (Side.RIGHT, connection.to_name, connection.to_pin),
            ):
                if name is None or pin is None:
                    continue
                pos = position(side, name, pin)
                if pos is not None:
                    positions.setdefault(connection.via_port, []).append(pos)

        def sort_key(row):
            i, _ = row
            if i not in positions:
                return (1, i)  # unconnected wires last, in wire order
            return (0, sum(positions[i]) / len(positions[i]))

        return sorted(rows, key=sort_key)

    @property
    def _compass(self) -> Tuple[str, str]:
        """Port compass points for (outgoing, incoming) edge ends.

        Wires are drawn as multi-colour parallel edges between ports. If the
        compass points face across the flow direction -- east/west under a
        top-to-bottom layout -- every edge has to loop sideways to reach its
        port, and the parallel colour stripes splay apart around that loop
        instead of running side by side. The wire then renders as a lens or
        squashed oval rather than a line.
        """
        return ("e", "w") if self.options.rankdir == "LR" else ("s", "n")

    def create_graph(self) -> Graph:
        dot = Graph()
        dot.body.append(f"// Graph generated by {APP_NAME} {__version__}\n")
        dot.body.append(f"// {APP_URL}\n")
        dot.attr(
            "graph",
            rankdir=self.options.rankdir,
            ranksep=f"{self.options.ranksep:g}",
            bgcolor=wv_colors.translate_color(self.options.bgcolor, "HEX"),
            nodesep=f"{self.options.nodesep:g}",
            fontname=self.options.fontname,
        )  # TODO: Add graph attribute: charset="utf-8",
        dot.attr(
            "node",
            shape="none",
            width="0",
            height="0",
            margin="0",  # Actual size of the node is entirely determined by the label.
            style="filled",
            fillcolor=wv_colors.translate_color(self.options.bgcolor_node, "HEX"),
            fontname=self.options.fontname,
        )
        # style=bold draws each colour stripe 2pt wide; penwidth overrides the
        # style width, so it is only emitted for non-default thicknesses to
        # keep the generated source stable.
        edge_attr = {"style": "bold", "fontname": self.options.fontname}
        if self.options.wire_thickness != 2:
            edge_attr["penwidth"] = f"{self.options.wire_thickness:g}"
        dot.attr("edge", **edge_attr)

        tb = self.options.rankdir == "TB"

        for connector in self.connectors.values():
            # If no wires connected (except maybe loop wires)?
            if not (connector.ports_left or connector.ports_right):
                connector.ports_left = True  # Use left side pins.

            html = []
            # fmt: off
            rows = [[f'{html_bgcolor(connector.bgcolor_title)}{remove_links(connector.name)}'
                        if connector.show_name else None],
                    [pn_info_string(HEADER_PN, None, remove_links(connector.pn)),
                     html_line_breaks(pn_info_string(HEADER_MPN, connector.manufacturer, connector.mpn)),
                     html_line_breaks(pn_info_string(HEADER_SPN, connector.supplier, connector.spn))],
                    [html_line_breaks(connector.type),
                     html_line_breaks(connector.subtype),
                     f'{connector.pincount}-pin' if connector.show_pincount else None,
                     translate_color(connector.color, self.options.color_mode) if connector.color else None,
                     html_colorbar(connector.color)],
                    '<!-- connector table -->' if connector.style != 'simple' and not tb else None,
                    [html_image(connector.image)],
                    [html_caption(connector.image)]]
            # fmt: on

            rows.extend(get_additional_component_table(self, connector))
            rows.append(
                [html_line_breaks(wrap_text(connector.notes, self.options.note_wrap))]
            )
            if tb and connector.style != "simple":
                html.extend(
                    self._tb_wrapper(
                        "\n".join(nested_html_table(rows)),
                        "<!-- connector table -->",
                        html_bgcolor_attr(connector.bgcolor),
                    )
                )
            else:
                html.extend(
                    nested_html_table(rows, html_bgcolor_attr(connector.bgcolor))
                )

            if tb and connector.style != "simple":
                pinhtml = self._pin_strip_tb(connector)
                html = [
                    row.replace("<!-- connector table -->", "\n".join(pinhtml))
                    for row in html
                ]
            elif connector.style != "simple":
                pinhtml = []
                pinhtml.append(
                    '<table border="0" cellspacing="0" cellpadding="3" cellborder="1">'
                )

                for pinindex, (pinname, pinlabel, pincolor) in enumerate(
                    zip_longest(
                        connector.pins, connector.pinlabels, connector.pincolors
                    )
                ):
                    if (
                        connector.hide_disconnected_pins
                        and not connector.visible_pins.get(pinname, False)
                    ):
                        continue

                    pinhtml.append("   <tr>")
                    if connector.ports_left:
                        pinhtml.append(f'    <td port="p{pinindex+1}l">{pinname}</td>')
                    if pinlabel:
                        pinhtml.append(f"    <td>{pinlabel}</td>")
                    if connector.pincolors:
                        if pincolor in wv_colors._color_hex.keys():
                            # fmt: off
                            pinhtml.append(f'    <td sides="tbl">{translate_color(pincolor, self.options.color_mode)}</td>')
                            pinhtml.append( '    <td sides="tbr">')
                            pinhtml.append( '     <table border="0" cellborder="1"><tr>')
                            pinhtml.append(f'      <td bgcolor="{wv_colors.translate_color(pincolor, "HEX")}" width="8" height="8" fixedsize="true"></td>')
                            pinhtml.append( '     </tr></table>')
                            pinhtml.append( '    </td>')
                            # fmt: on
                        else:
                            pinhtml.append('    <td colspan="2"></td>')

                    if connector.ports_right:
                        pinhtml.append(f'    <td port="p{pinindex+1}r">{pinname}</td>')
                    pinhtml.append("   </tr>")

                pinhtml.append("  </table>")

                if len(pinhtml) == 2:  # Table start and end with no rows between?
                    pinhtml = ["<!-- all pins hidden -->"]  # Avoid Graphviz error

                html = [
                    row.replace("<!-- connector table -->", "\n".join(pinhtml))
                    for row in html
                ]

            html = "\n".join(html)
            dot.node(
                connector.name,
                label=f"<\n{html}\n>",
                shape="box",
                style="filled",
                fillcolor=translate_color(self.options.bgcolor_connector, "HEX"),
                **gv_class("wv-part", f"wv-dsg-{connector.name}"),
            )

            if len(connector.loops) > 0:
                dot.attr("edge", color="#000000:#ffffff:#000000")
                if connector.ports_left:
                    loop_side = "l"
                    loop_dir = "n" if tb else "w"
                elif connector.ports_right:
                    loop_side = "r"
                    loop_dir = "s" if tb else "e"
                else:
                    raise Exception("No side for loops")
                for loop in connector.loops:
                    dot.edge(
                        f"{connector.name}:p{loop[0]}{loop_side}:{loop_dir}",
                        f"{connector.name}:p{loop[1]}{loop_side}:{loop_dir}",
                        label=" ",  # Work-around to avoid over-sized loops.
                        **gv_class(
                            "wv-wire",
                            f"wv-net-{connector.name}-p{loop[0]}",
                            f"wv-net-{connector.name}-p{loop[1]}",
                        ),
                    )

        # determine if there are double- or triple-colored wires in the harness;
        # if so, pad single-color wires to make all wires of equal thickness
        pad = any(
            len(colorstr) > 2
            for cable in self.cables.values()
            for colorstr in cable.colors
        )

        for cable in self.cables.values():
            html = []

            awg_fmt = ""
            if cable.show_equiv:
                # Only convert units we actually know about, i.e. currently
                # mm2 and awg --- other units _are_ technically allowed,
                # and passed through as-is.
                if cable.gauge_unit == "mm\u00B2":
                    awg_fmt = f" ({awg_equiv(cable.gauge)} AWG)"
                elif cable.gauge_unit.upper() == "AWG":
                    awg_fmt = f" ({mm2_equiv(cable.gauge)} mm\u00B2)"

            # fmt: off
            rows = [[f'{html_bgcolor(cable.bgcolor_title)}{remove_links(cable.name)}'
                        if cable.show_name else None],
                    [pn_info_string(HEADER_PN, None,
                        remove_links(cable.pn)) if not isinstance(cable.pn, list) else None,
                     html_line_breaks(pn_info_string(HEADER_MPN,
                        cable.manufacturer if not isinstance(cable.manufacturer, list) else None,
                        cable.mpn if not isinstance(cable.mpn, list) else None)),
                     html_line_breaks(pn_info_string(HEADER_SPN,
                        cable.supplier if not isinstance(cable.supplier, list) else None,
                        cable.spn if not isinstance(cable.spn, list) else None))],
                    [html_line_breaks(cable.type),
                     f'{cable.wirecount}x' if cable.show_wirecount else None,
                     f'{cable.gauge} {cable.gauge_unit}{awg_fmt}' if cable.gauge else None,
                     '+ S' if cable.shield else None,
                     f'{cable.length} {cable.length_unit}' if (cable.length or 0) > 0 else None,
                     translate_color(cable.color, self.options.color_mode) if cable.color else None,
                     html_colorbar(cable.color)],
                    '<!-- wire table -->' if not tb else None,
                    [html_image(cable.image)],
                    [html_caption(cable.image)]]
            # fmt: on

            rows.extend(get_additional_component_table(self, cable))
            rows.append(
                [html_line_breaks(wrap_text(cable.notes, self.options.note_wrap))]
            )
            if tb:
                html.extend(
                    self._tb_wrapper(
                        "\n".join(nested_html_table(rows)),
                        "<!-- wire table -->",
                        html_bgcolor_attr(cable.bgcolor),
                    )
                )
            else:
                html.extend(nested_html_table(rows, html_bgcolor_attr(cable.bgcolor)))

            wirehtml = []
            # conductor table
            wirehtml.append('<table border="0" cellspacing="0" cellborder="0">')
            wirehtml.append("   <tr><td>&nbsp;</td></tr>")

            for i, (connection_color, wirelabel) in self._wire_display_rows(cable):
                wirehtml.append("   <tr>")
                wirehtml.append(f"    <td><!-- {i}_in --></td>")
                wirehtml.append(f"    <td>")

                wireinfo = []
                if cable.show_wirenumbers:
                    wireinfo.append(str(i))
                colorstr = wv_colors.translate_color(
                    connection_color, self.options.color_mode
                )
                if colorstr:
                    wireinfo.append(colorstr)
                if cable.wirelabels:
                    wireinfo.append(wirelabel if wirelabel is not None else "")
                wirehtml.append(f'     {":".join(wireinfo)}')

                wirehtml.append(f"    </td>")
                wirehtml.append(f"    <td><!-- {i}_out --></td>")
                wirehtml.append("   </tr>")

                # fmt: off
                bgcolors = ['#000000'] + get_color_hex(connection_color, pad=pad) + ['#000000']
                stripe_height = f"{self.options.wire_thickness:g}"
                wirehtml.append(f"   <tr>")
                wirehtml.append(f'    <td colspan="3" border="0" cellspacing="0" cellpadding="0" port="w{i}" height="{self.options.wire_thickness * len(bgcolors):g}">')
                wirehtml.append('     <table cellspacing="0" cellborder="0" border="0">')
                for j, bgcolor in enumerate(bgcolors[::-1]):  # Reverse to match the curved wires when more than 2 colors
                    wirehtml.append(f'      <tr><td colspan="3" cellpadding="0" height="{stripe_height}" bgcolor="{bgcolor if bgcolor != "" else wv_colors.default_color}" border="0"></td></tr>')
                wirehtml.append("     </table>")
                wirehtml.append("    </td>")
                wirehtml.append("   </tr>")
                # fmt: on

                # for bundles, individual wires can have part information
                if cable.category == "bundle":
                    # create a list of wire parameters
                    wireidentification = []
                    if isinstance(cable.pn, list):
                        wireidentification.append(
                            pn_info_string(
                                HEADER_PN, None, remove_links(cable.pn[i - 1])
                            )
                        )
                    manufacturer_info = pn_info_string(
                        HEADER_MPN,
                        (
                            cable.manufacturer[i - 1]
                            if isinstance(cable.manufacturer, list)
                            else None
                        ),
                        cable.mpn[i - 1] if isinstance(cable.mpn, list) else None,
                    )
                    supplier_info = pn_info_string(
                        HEADER_SPN,
                        (
                            cable.supplier[i - 1]
                            if isinstance(cable.supplier, list)
                            else None
                        ),
                        cable.spn[i - 1] if isinstance(cable.spn, list) else None,
                    )
                    if manufacturer_info:
                        wireidentification.append(html_line_breaks(manufacturer_info))
                    if supplier_info:
                        wireidentification.append(html_line_breaks(supplier_info))
                    # print parameters into a table row under the wire
                    if len(wireidentification) > 0:
                        # fmt: off
                        wirehtml.append('   <tr><td colspan="3">')
                        wirehtml.append('    <table border="0" cellspacing="0" cellborder="0"><tr>')
                        for attrib in wireidentification:
                            wirehtml.append(f"     <td>{attrib}</td>")
                        wirehtml.append("    </tr></table>")
                        wirehtml.append("   </td></tr>")
                        # fmt: on

            if cable.shield:
                wirehtml.append("   <tr><td>&nbsp;</td></tr>")  # spacer
                wirehtml.append("   <tr>")
                wirehtml.append("    <td><!-- s_in --></td>")
                wirehtml.append("    <td>Shield</td>")
                wirehtml.append("    <td><!-- s_out --></td>")
                wirehtml.append("   </tr>")
                if isinstance(cable.shield, str):
                    # shield is shown with specified color and black borders
                    shield_color_hex = wv_colors.get_color_hex(cable.shield)[0]
                    attributes = (
                        f'height="{3 * self.options.wire_thickness:g}" bgcolor="{shield_color_hex}" border="2" sides="tb"'
                    )
                    if self.options.shield_style == "dashed":
                        attributes += ' style="dashed"'
                elif self.options.shield_style == "dashed":
                    # HTML-like labels cannot dash a filled cell, so the
                    # dashed strip is drawn as dashed top/bottom cell borders
                    attributes = (
                        f'height="{self.options.wire_thickness:g}" border="1" sides="tb" style="dashed"'
                    )
                else:
                    # shield is shown as a thin black wire
                    attributes = f'height="{self.options.wire_thickness:g}" bgcolor="#000000" border="0"'
                # fmt: off
                wirehtml.append(f'   <tr><td colspan="3" cellpadding="0" {attributes} port="ws"></td></tr>')
                # fmt: on

            wirehtml.append("   <tr><td>&nbsp;</td></tr>")
            wirehtml.append("  </table>")

            if tb:
                # replace the left-to-right wire table with its transpose;
                # the block above still ran to define shield_color_hex etc.
                wirehtml = self._wire_strip_tb(cable, pad)

            html = [
                row.replace("<!-- wire table -->", "\n".join(wirehtml)) for row in html
            ]

            # connections
            for connection in cable.connections:
                if isinstance(connection.via_port, int):
                    # check if it's an actual wire and not a shield
                    edge_attrs = {
                        "color": ":".join(
                            ["#000000"]
                            + wv_colors.get_color_hex(
                                cable.colors[connection.via_port - 1], pad=pad
                            )
                            + ["#000000"]
                        ),
                    }
                    if self.options.shield_style == "dashed":
                        # edge attributes persist; a preceding shield edge may
                        # have switched the style to dashed, so switch it back
                        edge_attrs["style"] = "bold"
                    dot.attr("edge", **edge_attrs)
                else:  # it's a shield connection
                    # shield is shown with specified color and black borders, or as a thin black wire otherwise
                    edge_attrs = {
                        "color": (
                            ":".join(["#000000", shield_color_hex, "#000000"])
                            if isinstance(cable.shield, str)
                            else "#000000"
                        ),
                    }
                    if self.options.shield_style == "dashed":
                        # keep bold so stripe/pen width matches the wires
                        edge_attrs["style"] = "dashed,bold"
                    dot.attr("edge", **edge_attrs)
                # Net-membership tokens: the two half-edges of a wire share
                # the cable-side token; edges tapping the same connector pin
                # share the pin-side token. The HTML template unions them to
                # highlight whole nets across splices and daisy-chains.
                wire_token = (
                    f"wv-net-{cable.name}-w{connection.via_port}"
                    if isinstance(connection.via_port, int)
                    else f"wv-net-{cable.name}-ws"
                )
                if connection.from_pin is not None:  # connect to left
                    from_connector = self.connectors[connection.from_name]
                    from_pin_index = from_connector.pins.index(connection.from_pin)
                    from_port_str = (
                        f":p{from_pin_index+1}r"
                        if from_connector.style != "simple"
                        else ""
                    )
                    out_c, in_c = self._compass
                    code_left_1 = f"{connection.from_name}{from_port_str}:{out_c}"
                    code_left_2 = f"{cable.name}:w{connection.via_port}:{in_c}"
                    dot.edge(
                        code_left_1,
                        code_left_2,
                        **gv_class(
                            "wv-wire",
                            wire_token,
                            f"wv-net-{connection.from_name}-p{connection.from_pin}",
                        ),
                    )
                    if from_connector.show_name and self.options.wirelabel_detail != "none":
                        from_info = [
                            str(connection.from_name),
                            str(connection.from_pin),
                        ]
                        if (
                            from_connector.pinlabels
                            and self.options.wirelabel_detail == "full"
                        ):
                            pinlabel = from_connector.pinlabels[from_pin_index]
                            if pinlabel != "":
                                from_info.append(pinlabel)
                        from_string = ":".join(from_info)
                    else:
                        from_string = ""
                    html = [
                        row.replace(f"<!-- {connection.via_port}_in -->", from_string)
                        for row in html
                    ]
                if connection.to_pin is not None:  # connect to right
                    to_connector = self.connectors[connection.to_name]
                    to_pin_index = to_connector.pins.index(connection.to_pin)
                    to_port_str = (
                        f":p{to_pin_index+1}l" if to_connector.style != "simple" else ""
                    )
                    out_c, in_c = self._compass
                    code_right_1 = f"{cable.name}:w{connection.via_port}:{out_c}"
                    code_right_2 = f"{connection.to_name}{to_port_str}:{in_c}"
                    dot.edge(
                        code_right_1,
                        code_right_2,
                        **gv_class(
                            "wv-wire",
                            wire_token,
                            f"wv-net-{connection.to_name}-p{connection.to_pin}",
                        ),
                    )
                    if to_connector.show_name and self.options.wirelabel_detail != "none":
                        to_info = [str(connection.to_name), str(connection.to_pin)]
                        if (
                            to_connector.pinlabels
                            and self.options.wirelabel_detail == "full"
                        ):
                            pinlabel = to_connector.pinlabels[to_pin_index]
                            if pinlabel != "":
                                to_info.append(pinlabel)
                        to_string = ":".join(to_info)
                    else:
                        to_string = ""
                    html = [
                        row.replace(f"<!-- {connection.via_port}_out -->", to_string)
                        for row in html
                    ]

            style, bgcolor = (
                ("filled,dashed", self.options.bgcolor_bundle)
                if cable.category == "bundle"
                else ("filled", self.options.bgcolor_cable)
            )
            html = "\n".join(html)
            dot.node(
                cable.name,
                label=f"<\n{html}\n>",
                shape="box",
                style=style,
                fillcolor=translate_color(bgcolor, "HEX"),
                **gv_class("wv-part", f"wv-dsg-{cable.name}"),
            )

        # mates
        for mate in self.mates:
            if mate.shape[-1] == ">":
                dir = "both" if mate.shape[0] == "<" else "forward"
            else:
                dir = "back" if mate.shape[0] == "<" else "none"

            if isinstance(mate, MatePin):
                color = "#000000"
            elif isinstance(mate, MateComponent):
                color = "#000000:#000000"
            else:
                raise Exception(f"{mate} is an unknown mate")

            from_connector = self.connectors[mate.from_name]
            to_connector = self.connectors[mate.to_name]
            if isinstance(mate, MatePin) and from_connector.style != "simple":
                from_pin_index = from_connector.pins.index(mate.from_pin)
                from_port_str = f":p{from_pin_index+1}r"
            else:  # MateComponent or style == 'simple'
                from_port_str = ""
            if isinstance(mate, MatePin) and to_connector.style != "simple":
                to_pin_index = to_connector.pins.index(mate.to_pin)
                to_port_str = f":p{to_pin_index+1}l"
            else:  # MateComponent or style == 'simple'
                to_port_str = ""
            out_c, in_c = self._compass
            code_from = f"{mate.from_name}{from_port_str}:{out_c}"
            code_to = f"{mate.to_name}{to_port_str}:{in_c}"

            dot.attr("edge", color=color, style="dashed", dir=dir)
            # optional small label naming what the dashed arrow means:
            # "mate" for bidirectional mating arrows (<--> / <=>), "into"
            # for directional insertion arrows (--> and its reverse)
            label_attrs = {}
            if self.options.mate_labels:
                label_attrs = {
                    "label": "mate" if dir in ("both", "none") else "into",
                    "fontname": self.options.fontname,
                    "fontsize": "10",
                }
            dot.edge(code_from, code_to, **label_attrs, **gv_class("wv-mate"))

        # ordering hints: each group becomes a rank=same subgraph whose
        # members are chained with invisible edges, so GraphViz places them
        # in one rank stacked in the given order (top-to-bottom under LR,
        # left-to-right under TB). Loose invisible edges are not enough --
        # without the shared rank, dot's crossing minimization is free to
        # ignore them. Unknown names are an error rather than a silently
        # ignored hint.
        if self.options.order:
            known = self.connectors.keys() | self.cables.keys()
            unknown = list(
                dict.fromkeys(  # dedupe, preserving first-mention order
                    name
                    for group in self.options.order
                    for name in group
                    if name not in known
                )
            )
            if unknown:
                raise ValueError(
                    f"options.order references unknown designators: "
                    f"{', '.join(unknown)}"
                )
            for group in self.options.order:
                with dot.subgraph() as subgraph:
                    subgraph.attr(rank="same")
                    subgraph.attr("edge", style="invis")
                    for above, below in zip(group, group[1:]):
                        subgraph.edge(above, below)

        def typecheck(name: str, value: Any, expect: type) -> None:
            if not isinstance(value, expect):
                raise Exception(
                    f"Unexpected value type of {name}: Expected {expect}, got {type(value)}\n{value}"
                )

        # TODO?: Differ between override attributes and HTML?
        if self.tweak.override is not None:
            typecheck("tweak.override", self.tweak.override, dict)
            for k, d in self.tweak.override.items():
                typecheck(f"tweak.override.{k} key", k, str)
                typecheck(f"tweak.override.{k} value", d, dict)
                for a, v in d.items():
                    typecheck(f"tweak.override.{k}.{a} key", a, str)
                    typecheck(f"tweak.override.{k}.{a} value", v, (str, type(None)))

            # Override generated attributes of selected entries matching tweak.override.
            for i, entry in enumerate(dot.body):
                if isinstance(entry, str):
                    # Find a possibly quoted keyword after leading TAB(s) and followed by [ ].
                    match = re.match(
                        r'^\t*(")?((?(1)[^"]|[^ "])+)(?(1)") \[.*\]$', entry, re.S
                    )
                    keyword = match and match[2]
                    if keyword in self.tweak.override.keys():
                        for attr, value in self.tweak.override[keyword].items():
                            if value is None:
                                entry, n_subs = re.subn(
                                    f'( +)?{attr}=("[^"]*"|[^] ]*)(?(1)| *)', "", entry
                                )
                                if n_subs < 1:
                                    print(
                                        f"Harness.create_graph() warning: {attr} not found in {keyword}!"
                                    )
                                elif n_subs > 1:
                                    print(
                                        f"Harness.create_graph() warning: {attr} removed {n_subs} times in {keyword}!"
                                    )
                                continue

                            if len(value) == 0 or " " in value:
                                value = value.replace('"', r"\"")
                                value = f'"{value}"'
                            entry, n_subs = re.subn(
                                f'{attr}=("[^"]*"|[^] ]*)', f"{attr}={value}", entry
                            )
                            if n_subs < 1:
                                # If attr not found, then append it
                                entry = re.sub(r"\]$", f" {attr}={value}]", entry)
                            elif n_subs > 1:
                                print(
                                    f"Harness.create_graph() warning: {attr} overridden {n_subs} times in {keyword}!"
                                )

                        dot.body[i] = entry

        if self.tweak.append is not None:
            if isinstance(self.tweak.append, list):
                for i, element in enumerate(self.tweak.append, 1):
                    typecheck(f"tweak.append[{i}]", element, str)
                dot.body.extend(self.tweak.append)
            else:
                typecheck("tweak.append", self.tweak.append, str)
                dot.body.append(self.tweak.append)

        # Tweak processing above must be the last before returning dot.
        # Please don't insert any code that might change the dot contents
        # after tweak processing.

        return dot

    # cache for the GraphViz Graph object
    # do not access directly, use self.graph instead
    _graph = None

    @property
    def graph(self):
        if not self._graph:  # no cached graph exists, generate one
            self._graph = self.create_graph()
        return self._graph  # return cached graph

    @property
    def png(self):
        from io import BytesIO

        graph = self.graph
        data = BytesIO()
        data.write(graph.pipe(format="png"))
        data.seek(0)
        return data.read()

    @property
    def svg(self):  # TODO?: Verify xml encoding="utf-8" in SVG?
        graph = self.graph
        svg = embed_svg_images(graph.pipe(format="svg").decode("utf-8"), Path.cwd())
        if self.options.routing == "orthogonal":
            svg = orthogonalize(svg, self.options.rankdir, self.options.wire_thickness)
        return svg

    def output(
        self,
        filename: (str, Path),
        view: bool = False,
        cleanup: bool = True,
        fmt: tuple = ("html", "png", "svg", "tsv"),
    ) -> None:
        # graphical output
        graph = self.graph
        svg_already_exists = Path(
            f"{filename}.svg"
        ).exists()  # if SVG already exists, do not delete later
        # graphical output
        for f in fmt:
            if f in ("png", "svg", "html"):
                if f == "html":  # if HTML format is specified,
                    f = "svg"  # generate SVG for embedding into HTML
                # SVG file will be renamed/deleted later
                _filename = f"{filename}.tmp" if f == "svg" else filename
                # TODO: prevent rendering SVG twice when both SVG and HTML are specified
                graph.format = f
                graph.render(filename=_filename, view=view, cleanup=cleanup)
        # embed images into SVG output
        if "svg" in fmt or "html" in fmt:
            embed_svg_images_file(f"{filename}.tmp.svg")
            if self.options.routing == "orthogonal":
                path = Path(f"{filename}.tmp.svg")
                path.write_text(
                    orthogonalize(
                        path.read_text(encoding="utf-8"),
                        self.options.rankdir,
                        self.options.wire_thickness,
                    ),
                    encoding="utf-8",
                )
        # GraphViz output
        if "gv" in fmt:
            graph.save(filename=f"{filename}.gv")
        # BOM output
        bomlist = bom_list(self.bom())
        if "tsv" in fmt:
            file_write_text(f"{filename}.bom.tsv", tuplelist2tsv(bomlist))
        if "csv" in fmt:
            # TODO: implement CSV output (preferrably using CSV library)
            print("CSV output is not yet supported")
        # HTML output
        if "html" in fmt:
            generate_html_output(filename, bomlist, self.metadata, self.options)
        # PDF output
        if "pdf" in fmt:
            # TODO: implement PDF output
            print("PDF output is not yet supported")
        # delete SVG if not needed
        if "html" in fmt and not "svg" in fmt:
            # SVG file was just needed to generate HTML
            Path(f"{filename}.tmp.svg").unlink()
        elif "svg" in fmt:
            Path(f"{filename}.tmp.svg").replace(f"{filename}.svg")

    def bom(self):
        if not self._bom:
            self._bom = generate_bom(self)
        return self._bom
