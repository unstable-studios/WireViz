# -*- coding: utf-8 -*-
"""YAML loading for WireViz.

PyYAML follows the YAML spec in resolving duplicate mapping keys last-wins,
which is silent. For a harness description that is dangerous: two `connectors:`
blocks in one document produce a drawing and a BOM containing only the second,
with no diagnostic at all. `StrictSafeLoader` rejects duplicates instead.

Templates (`<<: *anchor`) are merged here and not by PyYAML, whose result depends
on the version: 6.0.4 can pick the wrong value when templates share a field, and
6.0.5 keeps only the last of several `<<:` lines.
See https://github.com/yaml/pyyaml/issues/1013 and
https://github.com/yaml/pyyaml/issues/1049.
"""

import yaml

from wireviz.wv_errors import DuplicateKeyError

MERGE_TAG = "tag:yaml.org,2002:merge"


class MergingSafeLoader(yaml.SafeLoader):
    """SafeLoader that merges templates the way PyYAML 6.0.3 and earlier did.

    A mapping's own fields override its templates. Of several `<<:` lines the
    last one wins; within one list (`<<: [*a, *b]`) the first one does.
    """

    def flatten_mapping(self, node):
        own = [pair for pair in node.value if pair[0].tag != MERGE_TAG]
        templates = [value for key, value in node.value if key.tag == MERGE_TAG]
        # Set before the templates are read, so one that contains itself ends
        node.value = own
        super().flatten_mapping(node)  # everything but merging

        merged = {}  # keeps one pair per field, however often templates nest
        for template in templates:
            if isinstance(template, yaml.SequenceNode):
                sources = template.value[::-1]
            else:
                sources = [template]
            for source in sources:
                if not isinstance(source, yaml.MappingNode):
                    raise yaml.constructor.ConstructorError(
                        "while constructing a mapping",
                        node.start_mark,
                        f"expected a mapping for merging, but found {source.id}",
                        source.start_mark,
                    )
                self.flatten_mapping(source)
                for key, value in source.value:
                    scalar = isinstance(key, yaml.ScalarNode)
                    merged[(key.tag, key.value) if scalar else id(key)] = (key, value)
        node.value = list(merged.values()) + own


class StrictSafeLoader(MergingSafeLoader):
    """SafeLoader that refuses duplicate mapping keys."""


def _construct_mapping(loader, node, deep=False):
    # Check the keys written literally in this mapping, BEFORE flatten_mapping
    # merges any anchor in. Overriding an inherited field (`<<: *anchor` then
    # `subtype: ...`) is legitimate YAML; the same key typed twice is not.
    seen = set()
    for key_node, _ in node.value:
        if key_node.tag == MERGE_TAG:
            continue
        key = key_node.value
        if key in seen:
            line = key_node.start_mark.line + 1
            raise DuplicateKeyError(
                f"Duplicate key {key!r} at line {line}. YAML would keep only "
                f"the last one, discarding the earlier value silently.",
                key,
                line,
            )
        seen.add(key)
    return MergingSafeLoader.construct_mapping(loader, node, deep=deep)


StrictSafeLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping
)


def safe_load(stream, strict: bool = False):
    """Parse a YAML document. With strict=True, duplicate keys raise."""
    return yaml.load(stream, Loader=StrictSafeLoader if strict else MergingSafeLoader)
