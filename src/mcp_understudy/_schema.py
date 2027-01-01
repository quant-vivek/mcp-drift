"""Normalising JSON Schemas, shared by the differ and the mock server.

Schemas come from servers we do not control, so nothing here assumes that they are valid,
finite or reasonably sized.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Final, TypeGuard
from urllib.parse import unquote

if TYPE_CHECKING:
    from collections.abc import Mapping

    from pydantic import JsonValue

    from mcp_understudy.models import JsonObject


class TooComplexError(Exception):
    """Working through a schema took more steps than the budget allows."""


class Budget:
    """Counts steps, so that a hostile or generated schema cannot hang the caller."""

    def __init__(self, steps: int) -> None:
        self._remaining = steps

    def spend(self) -> None:
        self._remaining -= 1
        if self._remaining < 0:
            raise TooComplexError


LOWER_BOUNDS: Final = ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties")

UPPER_BOUNDS: Final = ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties")

# Compared by equality only: adding one narrows, removing one widens, and the effect of
# altering one is not worked out.
OPAQUE: Final = (
    *("pattern", "format", "contentEncoding", "contentMediaType", "contentSchema"),
    *("multipleOf", "uniqueItems", "prefixItems", "additionalItems", "unevaluatedItems"),
    *("contains", "minContains", "maxContains", "patternProperties", "propertyNames"),
    *("unevaluatedProperties", "dependentRequired", "dependentSchemas", "dependencies"),
    *("if", "then", "else", "not", "allOf", "anyOf", "oneOf"),
    *("$ref", "$dynamicRef", "$recursiveRef"),
)

STRUCTURAL: Final = (
    *("type", "enum", "const", "properties", "required", "additionalProperties", "items"),
)

ASSERTIONS: Final = frozenset({*LOWER_BOUNDS, *UPPER_BOUNDS, *OPAQUE, *STRUCTURAL})

# Definitions are compared wherever they are referenced, so an unused one does not matter.
DEFINITIONS: Final = frozenset({"$defs", "definitions"})

NUMERIC_KEYWORDS: Final = frozenset(
    {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf", "format"}
)

KEYWORDS_BY_TYPE: Final[Mapping[str, frozenset[str]]] = {
    "string": frozenset(
        {"minLength", "maxLength", "pattern", "format"}
        | {"contentEncoding", "contentMediaType", "contentSchema"}
    ),
    "number": NUMERIC_KEYWORDS,
    "integer": NUMERIC_KEYWORDS,
    "array": frozenset(
        {"items", "prefixItems", "additionalItems", "unevaluatedItems", "minItems", "maxItems"}
        | {"uniqueItems", "contains", "minContains", "maxContains"}
    ),
    "object": frozenset(
        {"properties", "required", "additionalProperties", "patternProperties", "propertyNames"}
        | {"minProperties", "maxProperties", "unevaluatedProperties"}
        | {"dependentRequired", "dependentSchemas", "dependencies"}
    ),
}

TYPED_KEYWORDS: Final = frozenset().union(*KEYWORDS_BY_TYPE.values())


class SchemaDocument:
    """One root schema, with the operations that need its definitions."""

    def __init__(self, root: JsonObject, budget: Budget) -> None:
        self.root = root
        self._budget = budget

    def resolve(self, schema: JsonValue) -> JsonObject | None:
        """Follow references and merge ``allOf``. Returns ``None`` for a malformed schema."""
        self._budget.spend()
        if isinstance(schema, bool):
            return {} if schema else {"not": {}}
        if not isinstance(schema, dict):
            return None

        node = schema
        followed: set[str] = set()
        while isinstance(reference := node.get("$ref"), str) and reference not in followed:
            target = self._lookup(reference)
            if isinstance(target, bool):
                target = {} if target else {"not": {}}
            if not isinstance(target, dict):
                break  # External or dangling: "$ref" stays and is compared as text.
            followed.add(reference)
            node = {**target, **{key: value for key, value in node.items() if key != "$ref"}}

        if not is_well_formed(node):
            return None
        if isinstance(parts := node.get("allOf"), list):
            node = self._merge_all_of(node, parts) or node
        if "const" in node:
            constant = node["const"]
            node = {key: value for key, value in node.items() if key != "const"}
            node["enum"] = [constant]
        return node

    def _merge_all_of(self, node: JsonObject, parts: list[JsonValue]) -> JsonObject | None:
        """Fold ``allOf`` into the schema, or return ``None`` if it has to be compared whole."""
        merged: JsonObject | None = {key: item for key, item in node.items() if key != "allOf"}
        for part in parts:
            resolved = self.resolve(part)
            if resolved is None or merged is None:
                return None
            merged = merge_schemas(resolved, merged)
        return merged

    def branches(self, node: JsonObject) -> list[JsonObject]:
        """Split a resolved schema into alternatives with at most one type each.

        Annotations of the node itself are dropped, since the caller compares those once for
        the whole node. Branches of a union keep their own.
        """
        self._budget.spend()
        base = assertions(node)
        for keyword in ("anyOf", "oneOf"):
            options = base.get(keyword)
            if not isinstance(options, list) or not options:
                continue
            shared = {key: value for key, value in base.items() if key != keyword}
            result: list[JsonObject] = []
            for option in options:
                resolved = self.resolve(option)
                merged = None if resolved is None else merge_schemas(shared, resolved)
                if merged is None:
                    return [base]  # Compared whole, as an opaque keyword.
                notes = {key: value for key, value in merged.items() if key not in ASSERTIONS}
                result.extend({**notes, **branch} for branch in self.branches(merged))
            return result
        return split_by_type(base)

    def inline(self, value: JsonValue, followed: frozenset[str] = frozenset()) -> JsonValue:
        """Replace local references by their targets, so that edited definitions show up."""
        self._budget.spend()
        if isinstance(value, list):
            return [self.inline(item, followed) for item in value]
        if not isinstance(value, dict):
            return value
        reference = value.get("$ref")
        if isinstance(reference, str) and reference not in followed:
            target = self._lookup(reference)
            if isinstance(target, dict):
                siblings = {key: item for key, item in value.items() if key != "$ref"}
                return self.inline({**target, **siblings}, followed | {reference})
        return {
            key: self.inline(item, followed)
            for key, item in value.items()
            if key not in DEFINITIONS
        }

    def _lookup(self, reference: str) -> JsonValue:
        """Resolve a local JSON pointer such as ``#/$defs/City``, or return ``None``."""
        if reference == "#":
            return self.root
        if not reference.startswith("#/"):
            return None
        target: JsonValue = self.root
        for raw in reference[2:].split("/"):
            token = unquote(raw).replace("~1", "/").replace("~0", "~")
            if isinstance(target, dict) and token in target:
                target = target[token]
            elif isinstance(target, list) and token.isdecimal() and int(token) < len(target):
                target = target[int(token)]
            else:
                return None
        return target


def is_well_formed(node: JsonObject) -> bool:
    """Whether the keywords this module takes apart have the shapes it expects."""

    def list_of(keyword: str, kinds: type | tuple[type, ...]) -> bool:
        value = node.get(keyword, [])
        return isinstance(value, list) and all(isinstance(item, kinds) for item in value)

    return (
        (isinstance(node.get("type", ""), str) or list_of("type", str))
        and isinstance(node.get("properties", {}), dict)
        and isinstance(node.get("enum", []), list)
        and list_of("required", str)
        and all(list_of(keyword, (dict, bool)) for keyword in ("allOf", "anyOf", "oneOf"))
    )


def merge_schemas(first: JsonObject, second: JsonObject) -> JsonObject | None:
    """Combine two schemas that must both hold. ``None`` if that has no simple form.

    Where both have the same annotation, the second one wins.
    """
    result = dict(first)
    for key, value in second.items():
        if key not in result or key not in ASSERTIONS:
            result[key] = value
            continue
        existing = result[key]
        if canonical(existing) == canonical(value):
            continue
        combined: JsonValue = None
        if key == "properties" and isinstance(existing, dict) and isinstance(value, dict):
            both: JsonObject = {
                name: {"allOf": [existing[name], value[name]]} for name in existing if name in value
            }
            combined = {**existing, **value, **both}
        elif key == "required" and isinstance(existing, list) and isinstance(value, list):
            combined = [*existing, *(name for name in value if name not in existing)]
        elif key == "type":
            combined = intersect_types(existing, value)
        elif is_number(existing) and is_number(value):
            if key in LOWER_BOUNDS:
                combined = max(existing, value)
            elif key in UPPER_BOUNDS:
                combined = min(existing, value)
        if combined is None:
            return None
        result[key] = combined
    return result


def split_by_type(node: JsonObject) -> list[JsonObject]:
    """Turn ``{"type": ["string", "null"], ...}`` into one schema per type.

    Each keeps only the keywords that apply to its type: ``minimum`` says nothing about a string.
    """
    declared = node.get("type")
    if isinstance(declared, str):
        types = [declared]
    else:
        types = string_list(node, "type") if declared is not None else infer_types(node)
    values = node.get("enum")
    result: list[JsonObject] = []
    for name in dict.fromkeys(types):
        if name == "integer" and "number" in types:
            continue
        relevant = KEYWORDS_BY_TYPE.get(name, frozenset())
        branch = {
            key: value
            for key, value in node.items()
            if key not in TYPED_KEYWORDS or key in relevant
        }
        branch["type"] = name
        if isinstance(values, list):
            matching = [value for value in values if has_type(value, name)]
            if not matching:
                continue
            if name == "null":
                del branch["enum"]
            else:
                branch["enum"] = matching
        result.append(branch)
    return result or [node]


def infer_types(node: JsonObject) -> list[str]:
    """The types a schema without ``type`` evidently means, or none if it is open."""
    values = node.get("enum")
    if isinstance(values, list):
        types = [json_type(value) for value in values]
        return ["number" if name == "integer" and "number" in types else name for name in types]
    is_object, is_array = "properties" in node or "required" in node, "items" in node
    if is_object != is_array:
        return ["object" if is_object else "array"]
    return []


def json_type(value: JsonValue) -> str:
    if value is None:
        return "null"
    for kind, name in (
        (bool, "boolean"),  # Before int, which bool is a subclass of.
        (int, "integer"),
        (float, "number"),
        (str, "string"),
        (list, "array"),
    ):
        if isinstance(value, kind):
            return name
    return "object"


def has_type(value: JsonValue, name: str) -> bool:
    actual = json_type(value)
    if name == "integer" and isinstance(value, float):
        return value.is_integer()
    return actual == name or (name == "number" and actual == "integer")


def intersect_types(first: JsonValue, second: JsonValue) -> JsonValue:
    a = first if isinstance(first, list) else [first]
    b = second if isinstance(second, list) else [second]
    common = [name for name in a if name in b or (name == "integer" and "number" in b)]
    common += [name for name in b if name == "integer" and "number" in a and name not in common]
    if len(common) == 1:
        return common[0]
    return common or None


def canonical(value: JsonValue) -> str:
    """A text form that is equal for equal JSON, unlike ``==``, where ``True == 1``."""
    return json.dumps(value, sort_keys=True)


def assertions(node: JsonObject) -> JsonObject:
    """The part of a schema that restricts values, without descriptions and the like."""
    return {key: value for key, value in node.items() if key in ASSERTIONS}


def mapping(node: JsonObject, keyword: str) -> JsonObject:
    value = node.get(keyword)
    return value if isinstance(value, dict) else {}


def has_default(schema: JsonObject, name: str) -> bool:
    """Whether an object schema gives a default for one of its properties."""
    declared = mapping(schema, "properties").get(name)
    return isinstance(declared, dict) and "default" in declared


def string_list(node: JsonObject, keyword: str) -> list[str]:
    value = node.get(keyword)
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def is_number(value: JsonValue) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
