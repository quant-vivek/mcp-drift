"""Normalising JSON Schemas, shared by the differ and the mock server.

Schemas come from servers we do not control, so nothing here assumes that they are valid,
finite or reasonably sized.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final, TypeGuard
from urllib.parse import unquote, urldefrag, urljoin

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

    def refill(self, steps: int) -> None:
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
    *("multipleOf", "uniqueItems", "additionalItems", "unevaluatedItems"),
    *("contains", "minContains", "maxContains", "patternProperties", "propertyNames"),
    *("unevaluatedProperties", "dependentRequired", "dependentSchemas", "dependencies"),
    *("if", "then", "else", "not", "allOf", "anyOf", "oneOf"),
    *("$ref", "$dynamicRef", "$recursiveRef"),
)

STRUCTURAL: Final = (
    *("type", "enum", "const", "properties", "required", "additionalProperties"),
    *("items", "prefixItems"),
)

ASSERTIONS: Final = frozenset({*LOWER_BOUNDS, *UPPER_BOUNDS, *OPAQUE, *STRUCTURAL})

# Definitions are compared wherever they are referenced, so an unused one does not matter.
DEFINITIONS: Final = frozenset({"$defs", "definitions"})

# Names that references can use. Following the references shows what changed behind them.
IDENTITY: Final = frozenset({"$id", "$anchor", "$dynamicAnchor", "$recursiveAnchor"})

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

# Keywords whose keys are names and not keywords, however they look.
MAPS: Final = DEFINITIONS | {
    *("properties", "patternProperties", "dependentSchemas", "dependentRequired", "dependencies"),
}

# Lists whose order means nothing.
_SETS: Final = frozenset({"required", "type", "enum", "anyOf", "oneOf", "allOf"})

# Keywords that only have a meaning together, so that they cannot be merged one by one.
_GROUPS: Final = (
    ("items", "prefixItems", "additionalItems"),
    ("contains", "minContains", "maxContains"),
    ("if", "then", "else"),
)

_MAX_PAIRS: Final = 20_000
_MAX_OPTIONS: Final = 500


class SchemaDocument:
    """One root schema, with the operations that need its definitions."""

    def __init__(self, root: JsonObject, budget: Budget) -> None:
        self.root = root
        self._budget = budget
        self.has_loose_ends = False
        """Whether a reference was met whose target is unknown, or not known for certain."""
        self._has_one_of = False
        base = root.get("$id")
        self._base = urldefrag(base).url if isinstance(base, str) else ""
        self._named = self._find_names()

    def _find_names(self) -> dict[str, JsonValue]:
        """The subschemas that references can name by ``$id`` or ``$anchor``."""
        named: dict[str, JsonValue] = {}
        todo: list[tuple[JsonValue, bool]] = [(self.root, False)]
        while todo:
            value, is_embedded = todo.pop()
            if isinstance(value, list):
                todo.extend((item, is_embedded) for item in value)
            if not isinstance(value, dict):
                continue
            self._has_one_of = self._has_one_of or "oneOf" in value
            name = value.get("$id")
            if isinstance(name, str) and value is not self.root:
                # The same name twice leaves open which one is meant.
                name = self._address(name)
                named[name] = None if name in named else value
                is_embedded = is_embedded or not name.startswith("#")
            for keyword in ("$anchor", "$dynamicAnchor"):
                if isinstance(anchor := value.get(keyword), str) and not is_embedded:
                    anchor = self._address(f"#{anchor}")
                    named[anchor] = None if anchor in named else value
            reference = value.get("$ref")
            if is_embedded and isinstance(reference, str) and reference.startswith("#"):
                self.has_loose_ends = True  # Relative to the embedded schema, not to the root.
            todo.extend((item, is_embedded) for item in value.values())
        return named

    def _address(self, reference: str) -> str:
        """A reference in full, as far as the address of the schema is known."""
        try:
            return urljoin(self._base, reference) if self._base else reference
        except ValueError:
            return reference

    def definitions(self) -> str:
        """A text form of all definitions that changes when one of them restricts other values."""
        return canonical({key: restrictions(self.root.get(key), names=True) for key in DEFINITIONS})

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
            siblings = {key: value for key, value in node.items() if key != "$ref"}
            # These act on the whole, including what the target says.
            last = {"unevaluatedProperties", "unevaluatedItems"}
            if restricting := {k: v for k, v in assertions(siblings).items() if k not in last}:
                # Both hold. Draft 7 ignores the siblings, but many of its validators do not.
                rest = {key: value for key, value in siblings.items() if key not in restricting}
                node = {**rest, "allOf": [target, restricting]}
                break
            node = {**target, **siblings}
        if "$dynamicRef" in node or "$recursiveRef" in node:
            self.has_loose_ends = True

        if not is_well_formed(node):
            return None
        node = modernise(node)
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
            if len(parts) > 1 and resolved.keys() & {"unevaluatedProperties", "unevaluatedItems"}:
                return None  # These only know about their own part.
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
                if resolved is not None and have_no_common_type(shared, resolved):
                    continue  # Nothing can fit this option.
                merged = None if resolved is None else merge_schemas(shared, resolved)
                if merged is None:
                    return [base]  # Compared whole, as an opaque keyword.
                notes = {key: value for key, value in merged.items() if key not in ASSERTIONS}
                result.extend({**notes, **branch} for branch in self.branches(merged))
            return join_enums(result) or [{"not": {}}]
        return split_by_type(base)

    def has_overlap(self, node: JsonObject, keyword: str) -> bool:
        """Whether a union of a resolved schema has, at some level, a ``oneOf`` that is not exact.

        That is one with options that a value might share. Such a value is not valid, although
        each of the options accepts it.
        """
        options = node.get(keyword)
        if not self._has_one_of or not isinstance(options, list):
            return False
        resolved = [self.resolve(option) for option in options]
        if None in resolved:
            return keyword == "oneOf"
        nodes = [option for option in resolved if option is not None]
        if any(self.is_inexact(option) for option in nodes):
            return True
        if keyword == "anyOf" or len(nodes) < 2:
            return False

        contents, tag = self._describe(node, nodes)
        return may_share_values(contents, tag)

    def is_distinct(self, node: JsonObject, index: int) -> bool:
        """Whether it is certain that one option of a ``oneOf`` shares no value with the others."""
        options = node.get("oneOf")
        nodes = [self.resolve(option) for option in options] if isinstance(options, list) else []
        if None in nodes:
            return False
        contents, tag = self._describe(node, [option for option in nodes if option is not None])
        one = contents.pop(index)
        return not any(may_share_values([one, other], tag) for other in contents)

    def _describe(
        self, node: JsonObject, options: list[JsonObject]
    ) -> tuple[list[Contents], JsonValue]:
        """What the options of a union accept, and the name of the property that tags them."""
        tag = mapping(node, "discriminator").get("propertyName")
        split = [self.branches(option) for option in options]
        # Only a property that is always there can rule out that two options share a value. That
        # includes the tag of a union, which some libraries do not list as required.
        names = {name for group in split for one in group for name in string_list(one, "required")}
        names |= {tag} if isinstance(tag, str) else set()
        return [self._contents(group, names) for group in split], tag

    def is_inexact(self, schema: JsonValue) -> bool:
        """Whether a schema has such a union, so that taking it apart makes it look wider."""
        node = self.resolve(schema)
        return node is not None and any(self.has_overlap(node, key) for key in ("anyOf", "oneOf"))

    def allows_any_name(self, names: JsonValue) -> bool:
        """Whether a schema in ``propertyNames`` rules nothing out. Names are always strings."""
        node = self.resolve(names)
        if node is None:
            return False
        limits = assertions(node)
        types = limits.pop("type", "string")
        return not limits and "string" in (types if isinstance(types, list) else [types])

    def _contents(self, branches: list[JsonObject], names: set[str]) -> Contents:
        """What one option accepts, in a form that is quick to compare."""
        objects = [branch for branch in branches if branch.get("type") == "object"]
        others = [branch for branch in branches if branch.get("type") != "object"]
        return Contents(
            values=Values.of(others),
            objects=[
                (
                    branch,
                    {
                        name: Values.of(self.branches(self.resolve(declared) or {}))
                        for name, declared in mapping(branch, "properties").items()
                        if name in names
                    },
                )
                for branch in objects
            ],
        )

    def inline(
        self, value: JsonValue, followed: frozenset[str] = frozenset(), *, is_map: bool = False
    ) -> JsonValue:
        """Replace local references by their targets, so that edited definitions show up."""
        self._budget.spend()
        if isinstance(value, list):
            return [self.inline(item, followed) for item in value]
        if not isinstance(value, dict):
            return value
        if is_map:
            return {name: self.inline(item, followed) for name, item in value.items()}
        if "$dynamicRef" in value or "$recursiveRef" in value:
            self.has_loose_ends = True
        reference = value.get("$ref")
        if isinstance(reference, str) and reference not in followed:
            target = self._lookup(reference)
            if isinstance(target, dict):
                siblings = {key: item for key, item in value.items() if key != "$ref"}
                whole: JsonObject = (
                    {"allOf": [target, siblings]}
                    if assertions(siblings)
                    else {**target, **siblings}
                )
                return self.inline(whole, followed | {reference})
        return {
            key: item
            if key in ("enum", "const")
            else self.inline(item, followed, is_map=key in MAPS)
            for key, item in value.items()
            if key not in DEFINITIONS
        }

    def _lookup(self, reference: str) -> JsonValue:
        """Find what a reference such as ``#/$defs/City`` leads to, or return ``None``."""
        full = self._address(reference)
        document, _, fragment = full.partition("#")
        start = self.root if document == self._base else self._named.get(document)
        target = self._named.get(full)
        if target is None and (not fragment or fragment.startswith("/")):
            target = self._follow_pointer(fragment, start)
        # A full address is external, unless it can belong to a definition with an address.
        has_addresses = any(not name.startswith(f"{self._base}#") for name in self._named)
        is_local = document == self._base or has_addresses
        self.has_loose_ends = self.has_loose_ends or (target is None and is_local)
        return target

    @staticmethod
    def _follow_pointer(pointer: str, root: JsonValue) -> JsonValue:
        target = root
        for raw in pointer.split("/")[1:]:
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


def modernise(node: JsonObject) -> JsonObject:
    """Write what older drafts spell differently the way that the 2020-12 draft does."""
    items, result = node.get("items"), dict(node)
    if isinstance(items, list) and "prefixItems" not in node:
        del result["items"]
        rest = result.pop("additionalItems", True)
        result["prefixItems"] = items
        if rest is not True:
            result["items"] = rest
    dependencies = node.get("dependencies")
    if isinstance(dependencies, dict) and not node.keys() & {
        "dependentRequired",
        "dependentSchemas",
    }:
        del result["dependencies"]
        names: JsonObject = {k: item for k, item in dependencies.items() if isinstance(item, list)}
        schemas = {key: item for key, item in dependencies.items() if key not in names}
        result |= {"dependentRequired": names} if names else {}
        result |= {"dependentSchemas": schemas} if schemas else {}
    for keyword in ("patternProperties", "prefixItems"):
        if result.get(keyword) in ({}, []):
            del result[keyword]
    return result


def is_restrictive(value: JsonValue) -> bool:
    """Whether a keyword such as ``additionalProperties`` rules anything out."""
    return value is not None and value is not True and value != {}


def are_entangled(first: JsonObject, second: JsonObject) -> bool:
    """Whether keywords of two schemas would act on each other if they stood in one schema."""
    for one, other in ((first, second), (second, first)):
        if is_restrictive(one.get("additionalProperties")):
            extra = mapping(other, "properties").keys() - mapping(one, "properties").keys()
            if extra or mapping(other, "patternProperties"):
                return True
    for group in _GROUPS:
        a: JsonObject = {key: first[key] for key in group if key in first}
        b: JsonObject = {key: second[key] for key in group if key in second}
        if a and b and canonical(a) != canonical(b):
            return True
    return False


@dataclass(frozen=True, slots=True)
class Values:
    """Roughly which values some branches accept: constants, and all values of some types."""

    constants: frozenset[str]
    constant_types: frozenset[JsonValue]
    types: frozenset[JsonValue]
    """``None`` stands for a branch that could accept any type."""

    @classmethod
    def of(cls, branches: list[JsonObject]) -> Values:
        constants: set[str] = set()
        constant_types: set[JsonValue] = set()
        types: set[JsonValue] = set()
        for branch in branches:
            name = branch.get("type")
            # A whole number belongs to both.
            kind = "number" if name == "integer" else name if isinstance(name, str) else None
            values = branch.get("enum")
            if isinstance(values, list) and kind is not None:
                constants.update(map(canonical, values))
                constant_types.add(kind)
            else:
                types.add(kind)
        return cls(frozenset(constants), frozenset(constant_types), frozenset(types))

    def may_share(self, other: Values) -> bool:
        mine, theirs = self.types | self.constant_types, other.types | other.constant_types
        return bool(
            (None in self.types and theirs)
            or (None in other.types and mine)
            or self.types & theirs
            or other.types & mine
            or self.constants & other.constants
        )


@dataclass(frozen=True, slots=True)
class Contents:
    """What an option of a union accepts."""

    values: Values
    objects: list[tuple[JsonObject, dict[str, Values]]]
    """Each kind of object, with the values of the properties that can tell it from others."""


def may_share_values(options: list[Contents], tag: JsonValue) -> bool:
    """Whether some value might be valid under two of the options."""
    if not any(option.objects or option.values.types for option in options):
        constants = [option.values.constants for option in options]
        return sum(map(len, constants)) > len(frozenset().union(*constants))
    if len(options) > _MAX_OPTIONS:
        return True
    pairs = [(a, b) for i, a in enumerate(options) for b in options[i + 1 :]]
    if any(
        first.values.may_share(second.values)
        or (first.objects and second.values.types & {None, "object"})
        or (second.objects and first.values.types & {None, "object"})
        for first, second in pairs
    ):
        return True
    if sum(len(option.objects) for option in options) ** 2 > _MAX_PAIRS:
        return not _are_tagged(options)
    return any(
        not _are_distinct(one, other, tag)
        for first, second in pairs
        for one in first.objects
        for other in second.objects
    )


def _are_tagged(options: list[Contents]) -> bool:
    """Whether all options are objects that one required property with a constant tells apart."""
    objects = [item for option in options for item in option.objects]
    for name in objects[0][1]:
        tags = [properties.get(name) for _, properties in objects]
        constants = [found.constants for found in tags if found is not None and not found.types]
        if (
            len(constants)
            == len(objects)
            == sum(name in string_list(branch, "required") for branch, _ in objects)
        ):
            return sum(map(len, constants)) == len(frozenset().union(*constants))
    return False


def _are_distinct(
    first: tuple[JsonObject, dict[str, Values]],
    second: tuple[JsonObject, dict[str, Values]],
    tag: JsonValue,
) -> bool:
    """Whether it is certain that no object is valid under both branches."""
    for (one, ones), (other, others) in ((first, second), (second, first)):
        for name in {*string_list(one, "required"), *([tag] if isinstance(tag, str) else [])}:
            if name in ones and name in others:
                if not ones[name].may_share(others[name]):
                    return True
            elif (
                name in string_list(one, "required")
                and name not in mapping(other, "properties")
                and other.get("additionalProperties") is False
                and "patternProperties" not in other
            ):
                return True
    return False


def have_no_common_type(first: JsonObject, second: JsonObject) -> bool:
    a, b = first.get("type"), second.get("type")
    return a is not None and b is not None and intersect_types(a, b) is None


def merge_schemas(first: JsonObject, second: JsonObject) -> JsonObject | None:
    """Combine two schemas that must both hold. ``None`` if that has no simple form.

    Where both have the same annotation, the second one wins.
    """
    if are_entangled(first, second):
        return None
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
            if name == "null" or (name == "boolean" and len(set(map(canonical, matching))) == 2):
                del branch["enum"]
            else:
                branch["enum"] = matching
        result.append(branch)
    return result or [node]


def join_enums(branches: list[JsonObject]) -> list[JsonObject]:
    """Turn a union of constants, which differ in nothing else, into one list of values."""
    result: list[JsonObject] = []
    found: dict[str, JsonObject] = {}
    for branch in branches:
        values = branch.get("enum")
        if not isinstance(values, list) or branch.keys() - ASSERTIONS:
            result.append(branch)
            continue
        key = canonical({key: item for key, item in branch.items() if key != "enum"})
        if key not in found:
            found[key] = dict(branch)
            result.append(found[key])
            continue
        known = found[key]["enum"]
        if isinstance(known, list):
            found[key]["enum"] = [*known, *values]
    return [simpler for branch in result for simpler in split_by_type(branch)]


def infer_types(node: JsonObject) -> list[str]:
    """The types a schema without ``type`` evidently means, or none if it is open."""
    values = node.get("enum")
    if isinstance(values, list):
        types = [json_type(value) for value in values]
        return ["number" if name == "integer" and "number" in types else name for name in types]
    is_object = bool(node.keys() & KEYWORDS_BY_TYPE["object"])
    is_array = bool(node.keys() & KEYWORDS_BY_TYPE["array"])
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
    text = json.dumps(value, sort_keys=True)
    # In JSON Schema, 1.0 and 1 are the same number.
    return json.dumps(_with_whole_numbers(value), sort_keys=True) if ".0" in text else text


def _with_whole_numbers(value: JsonValue) -> JsonValue:
    if isinstance(value, list):
        return [_with_whole_numbers(item) for item in value]
    if isinstance(value, dict):
        return {key: _with_whole_numbers(item) for key, item in value.items()}
    return int(value) if isinstance(value, float) and value.is_integer() else value


def assertions(node: JsonObject) -> JsonObject:
    """The part of a schema that restricts values, without descriptions and the like."""
    return {key: value for key, value in node.items() if key in ASSERTIONS}


def restrictions(value: JsonValue, *, names: bool = False) -> JsonValue:
    """A schema without anything that does not restrict values, at every level.

    With ``names``, ``value`` maps names to schemas, and the names stay whatever they are.
    """
    if isinstance(value, list):
        return [restrictions(item) for item in value]
    if not isinstance(value, dict):
        return value
    if names:
        # A list is one of names here, as in "dependentRequired".
        return {
            name: sorted(item, key=canonical) if isinstance(item, list) else restrictions(item)
            for name, item in value.items()
        }
    result = {
        key: item if key in ("enum", "const") else restrictions(item, names=key in MAPS)
        for key, item in value.items()
        if key in ASSERTIONS or key in DEFINITIONS or key in IDENTITY
    }
    return {
        key: sorted(item, key=canonical) if key in _SETS and isinstance(item, list) else item
        for key, item in result.items()
    }


def mapping(node: JsonObject, keyword: str) -> JsonObject:
    value = node.get(keyword)
    return value if isinstance(value, dict) else {}


def has_default(document: SchemaDocument, schema: JsonObject, name: str) -> bool:
    """Whether an object schema gives a default for one of its properties."""
    declared = mapping(schema, "properties").get(name)
    return declared is not None and "default" in (document.resolve(declared) or {})


def string_list(node: JsonObject, keyword: str) -> list[str]:
    value = node.get(keyword)
    return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []


def is_number(value: JsonValue) -> TypeGuard[int | float]:
    return isinstance(value, (int, float)) and not isinstance(value, bool)
