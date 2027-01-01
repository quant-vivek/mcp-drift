"""Random schemas, checked against an independent validator.

If some value is valid under the old schema and not under the new one, a consumer sending it
breaks, so an input change must be reported as breaking. For output it is the other way around.
"""

from __future__ import annotations

import copy
import random
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from helpers import diff_input, diff_output, diff_tools, obj, tool, worst
from mcp_understudy import Severity
from mcp_understudy.mocker import _validator

SCHEMAS_PER_SEED = 300

SCALARS: list[Any] = ["", "a", "bb", "ccc", 0, 1, 3, 5, 2.5, -1, None, True, False, [], {}]
TYPES: list[Any] = [
    *("string", "integer", "number", "null", "boolean"),
    *(["string", "null"], ["integer", "string"]),
]


def _random_schema(rng: random.Random, depth: int = 2) -> dict[str, Any]:
    choice = rng.random()
    if depth and choice < 0.25:
        return {"anyOf": [_random_schema(rng, depth - 1) for _ in range(rng.randint(1, 3))]}
    if depth and choice < 0.5:
        properties = {name: _random_schema(rng, depth - 1) for name in "ab" if rng.random() < 0.7}
        schema: dict[str, Any] = {
            "type": "object",
            "properties": properties,
            "required": [name for name in properties if rng.random() < 0.4],
        }
        if rng.random() < 0.3:
            schema["additionalProperties"] = rng.choice([False, True, _random_schema(rng, 0)])
        return schema
    if depth and choice < 0.58:
        return {"type": "array", "items": _random_schema(rng, depth - 1)}
    if depth and choice < 0.64:
        return {"allOf": [_random_schema(rng, 0), _random_schema(rng, 0)]}
    if choice > 0.97:
        return {}
    if choice > 0.85:
        return {"enum": rng.sample(["a", "bb", 1, 3, None, True, 2.5], rng.randint(1, 3))}
    schema = {"type": rng.choice(TYPES)}
    if rng.random() < 0.25:
        schema["minimum"] = rng.choice([0, 2, 4])
    if rng.random() < 0.2:
        schema["maxLength"] = rng.choice([1, 2])
    return schema


def _subschemas(schema: dict[str, Any]) -> list[dict[str, Any]]:
    children = [*schema.get("properties", {}).values(), *schema.get("anyOf", [])]
    children += schema.get("allOf", [])
    children += [
        schema[key]
        for key in ("items", "additionalProperties")
        if isinstance(schema.get(key), dict)
    ]
    return [schema, *(nested for child in children for nested in _subschemas(child))]


def _edited(rng: random.Random, schema: dict[str, Any]) -> dict[str, Any]:
    """The schema with one random part replaced, which is how schemas change in practice."""
    result = copy.deepcopy(schema)
    part, replacement = rng.choice(_subschemas(result)), _random_schema(rng, 1)
    part.clear()
    part.update(replacement)
    return result


def _random_values(rng: random.Random) -> list[Any]:
    nested = [*SCALARS, [1], ["a"], {"a": 1}]
    objects = [{name: rng.choice(nested) for name in "ab" if rng.random() < 0.7} for _ in range(60)]
    return [*SCALARS, *([scalar] for scalar in SCALARS), *objects]


def _alternatives(schema: dict[str, Any]) -> list[dict[str, Any]]:
    """The schemas that may describe a value at this position, with unions taken apart."""
    options = [*schema.get("anyOf", []), *schema.get("allOf", [])]
    return [found for option in options for found in _alternatives(option)] or [schema]


def _only_declared(value: Any, schemas: list[dict[str, Any]]) -> Any:
    """Drop object keys that the old schema does not declare at that position.

    By design, adding an optional parameter or a result field is a warning. In theory it can
    break a consumer that already used that name without it being declared, but reporting every
    addition as breaking would make the tool useless. Such values are therefore no evidence.
    """
    if isinstance(value, list):
        items = [found for s in schemas if "items" in s for found in _alternatives(s["items"])]
        return [_only_declared(item, items) for item in value]
    objects = [schema for schema in schemas if "properties" in schema]
    if not isinstance(value, dict) or not objects:
        return value
    result = {}
    for key, item in value.items():
        declarations = [s["properties"][key] for s in objects if key in s["properties"]]
        # In a typed map, the value type describes every key.
        maps = [s.get("additionalProperties") for s in objects]
        declarations += [values for values in maps if isinstance(values, dict) and values]
        if declarations:
            result[key] = _only_declared(
                item, [found for d in declarations for found in _alternatives(d)]
            )
    return result


# -- keywords that act on each other --------------------------------------------------------


def _rich_schema(rng: random.Random, depth: int = 2) -> dict[str, Any]:
    """Like ``_random_schema``, with references and keywords that depend on their neighbours."""
    choice = rng.random()
    if not depth or choice < 0.3:
        return _random_schema(rng, depth)
    if choice < 0.42:
        return {"oneOf": [_rich_schema(rng, depth - 1) for _ in range(rng.randint(1, 3))]}
    if choice < 0.52:
        first, second = ({name: _random_schema(rng, 0)} for name in "ab")
        parts: list[dict[str, Any]] = [
            {"type": "object", "properties": first},
            {"type": "object", "properties": second},
        ]
        if rng.random() < 0.5:
            parts[0]["additionalProperties"] = rng.choice([False, _random_schema(rng, 0)])
        return {"allOf": parts}
    if choice < 0.66:
        reference: dict[str, Any] = {"$ref": rng.choice(["#/$defs/D", "D", "#A"])}
        if rng.random() < 0.6:
            properties = {"b": _random_schema(rng, 0)}
            reference |= {
                "type": "object",
                "properties": properties,
                "required": [rng.choice("ab")],
            }
        return reference
    if choice < 0.84:
        schema: dict[str, Any] = {"type": "object"}
        options: dict[str, Any] = {
            "patternProperties": {"^a": _random_schema(rng, 0)},
            "properties": {"b": _random_schema(rng, 0)},
            "additionalProperties": rng.choice([False, True, _random_schema(rng, 0)]),
            "unevaluatedProperties": False,
            "dependentRequired": {"a": rng.choice([["b"], ["b", "ab"], ["ab"]])},
        }
        chances = (0.5, 0.5, 0.7, 0.2, 0.2)
    else:
        schema = {"type": "array"}
        options = {
            "prefixItems": [_random_schema(rng, 0) for _ in range(rng.randint(1, 2))],
            "items": rng.choice([False, _random_schema(rng, 0)]),
            "contains": _random_schema(rng, 0),
            "minContains": rng.choice([0, 1, 2]),
            "unevaluatedItems": False,
        }
        chances = (0.6, 0.6, 0.3, 0.2, 0.1)
    picked = [key for key, chance in zip(options, chances, strict=True) if rng.random() < chance]
    return {**schema, **{key: options[key] for key in picked}}


def _definition(rng: random.Random) -> dict[str, Any]:
    """Something to refer to, which may be a union that contains itself."""
    if rng.random() < 0.6:
        return _random_schema(rng, 1)
    nested = obj(a={"$ref": "D"}, b=_random_schema(rng, 0))
    return {rng.choice(["oneOf", "anyOf"]): [_random_schema(rng, 0), nested]}


def _with_definition(schema: dict[str, Any], definition: dict[str, Any]) -> dict[str, Any]:
    """A tool's input with a parameter ``x``, and a definition it can refer to in three ways."""
    definitions = {"D": {"$id": "D", **definition}, "A": {"$anchor": "A", **definition}}
    return {**obj("x", x=schema), "$defs": definitions}


def _rich_subschemas(schema: Any) -> list[dict[str, Any]]:
    if isinstance(schema, list):
        return [found for item in schema for found in _rich_subschemas(item)]
    if not isinstance(schema, dict):
        return []
    found = [schema]
    for key, item in schema.items():
        is_map = key in ("properties", "patternProperties")
        found += _rich_subschemas(list(item.values()) if is_map else item if key != "enum" else [])
    return [part for part in found if part is not schema.get("dependentRequired")]


def _rich_edit(rng: random.Random, schema: dict[str, Any]) -> dict[str, Any]:
    """Drop one keyword somewhere, replace it, or replace the whole subschema."""
    result = copy.deepcopy(schema)
    part, other = rng.choice(_rich_subschemas(result)), _rich_schema(rng, 1)
    keywords = [key for key in part if key != "type"]
    if keywords and rng.random() < 0.6:
        del part[rng.choice(keywords)]
        if rng.random() < 0.5 and other.get("type") == part.get("type"):
            part.update({key: item for key, item in other.items() if key not in part})
    else:
        part.clear()
        part.update(other)
    return result


def _edited_definition(rng: random.Random, definition: dict[str, Any]) -> dict[str, Any]:
    """Replace one part by something without references, which mean something else in there."""
    result = copy.deepcopy(definition)
    part = rng.choice(_rich_subschemas(result))
    part.clear()
    part.update(_random_schema(rng, 1))
    return result


def _declared_names(schemas: list[dict[str, Any]]) -> set[str]:
    """The keys that schemas say something about, out of those used in these tests."""
    parts = _rich_subschemas(schemas)
    names = {name for part in parts for name in part.get("properties", {})}
    names |= {"a", "ab"} if any("patternProperties" in part for part in parts) else set()
    is_map = any(isinstance(part.get("additionalProperties"), dict) for part in parts)
    return names | ({"a", "b", "ab", "c"} if is_map else set())


def _keys(value: Any) -> set[str]:
    if isinstance(value, list):
        return {key for item in value for key in _keys(item)}
    return {*value, *_keys(list(value.values()))} if isinstance(value, dict) else set()


def _rich_values(rng: random.Random) -> list[Any]:
    lists = [[rng.choice(SCALARS) for _ in range(rng.randint(1, 3))] for _ in range(40)]
    objects = [
        {
            name: rng.choice([*SCALARS, {"a": 1}])
            for name in ("a", "b", "ab", "c")
            if rng.random() < 0.5
        }
        for _ in range(60)
    ]
    return [*SCALARS, *lists, *objects]


@pytest.mark.parametrize("seed", range(6))
def test_no_break_is_hidden_by_keywords_that_act_on_each_other(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - reproducible, not secret
    breaks = 0
    for _ in range(SCHEMAS_PER_SEED):
        schema, definition = _rich_schema(rng), _definition(rng)
        edits_definition = "$ref" in str(schema) and rng.random() < 0.3
        old = _with_definition(schema, definition)
        new = (
            _with_definition(schema, _edited_definition(rng, definition))
            if edits_definition
            else _with_definition(_rich_edit(rng, schema), definition)
        )
        accepts_old, accepts_new = Draft202012Validator(old), Draft202012Validator(new)
        for key, loser, winner in (
            ("inputSchema", accepts_new, accepts_old),
            ("outputSchema", accepts_old, accepts_new),
        ):
            used = [schema, definition] if "$ref" in str(schema) else [schema]
            names = _declared_names(used) | {"x"}  # See _only_declared.
            broken = [
                value
                for value in _rich_values(rng)
                if _keys(value) <= names
                and winner.is_valid({"x": value})
                and not loser.is_valid({"x": value})
            ]
            if broken:
                breaks += 1
                report = diff_tools({**tool(), key: old}, {**tool(), key: new})
                # By design, opening or closing an object is a warning, as extra keys are ignored.
                if any("undeclared properties are" in change.message for change in report.changes):
                    continue
                assert worst(report) is Severity.BREAKING, (key, old, new, broken[0])
    assert breaks > SCHEMAS_PER_SEED / 3


def test_rich_schemas_never_differ_from_themselves() -> None:
    rng = random.Random(1)  # noqa: S311 - reproducible, not secret
    for _ in range(SCHEMAS_PER_SEED):
        schema = tool(inputSchema=_with_definition(_rich_schema(rng), _random_schema(rng, 1)))
        assert diff_tools(schema, copy.deepcopy(schema)).changes == ()


@pytest.mark.parametrize("seed", [21, 22, 23, 31, 33])
def test_no_real_break_goes_unreported(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - reproducible, not secret
    breaks = 0
    for _ in range(SCHEMAS_PER_SEED):
        old = _random_schema(rng)
        new = _edited(rng, old) if rng.random() < 0.8 else _random_schema(rng)
        values = [_only_declared(value, _alternatives(old)) for value in _random_values(rng)]
        accepts_old, accepts_new = Draft202012Validator(old), Draft202012Validator(new)
        validity = [(accepts_old.is_valid(v), accepts_new.is_valid(v)) for v in values]

        if (True, False) in validity:
            breaks += 1
            example = values[validity.index((True, False))]
            assert worst(diff_input(old, new)) is Severity.BREAKING, (old, new, example)
        if (False, True) in validity:
            breaks += 1
            example = values[validity.index((False, True))]
            assert worst(diff_output(old, new)) is Severity.BREAKING, (old, new, example)
    assert breaks > SCHEMAS_PER_SEED / 2  # Otherwise this test would prove very little.


# The largest whole number that JSON passes on exactly, and its neighbours on both ends.
EXACT = 2**53 - 1
NUMBERS = [-EXACT, 1 - EXACT, -1, 0, 2.5, 7, EXACT - 1, EXACT]


def _number_at_the_limits(rng: random.Random) -> dict[str, Any]:
    schema: dict[str, Any] = {
        "type": rng.choice(["integer", "integer", "number", ["integer", "null"]])
    }
    if rng.random() < 0.1:
        del schema["type"]
    if rng.random() < 0.6:
        schema["minimum"] = rng.choice([-(2**63), -EXACT, -EXACT, 1 - EXACT, 0, EXACT])
    if rng.random() < 0.6:
        schema["maximum"] = rng.choice([2**63, EXACT, EXACT, EXACT - 1, 5, -EXACT])
    return schema


def _map_with_names(rng: random.Random) -> dict[str, Any]:
    names: list[Any] = [
        *({"type": "string"}, {"type": ["string", "null"]}, {}, True, {"allOf": [{}, {}]}),
        *(False, {"type": "integer"}, {"type": "string", "maxLength": 1}, {"enum": ["a"]}),
        {"allOf": [{"type": "string"}, {"minLength": 2}]},
    ]
    schema: dict[str, Any] = {"type": "object", "additionalProperties": _number_at_the_limits(rng)}
    return {**schema, "propertyNames": rng.choice(names)} if rng.random() < 0.8 else schema


@pytest.mark.parametrize("seed", range(6))
def test_no_break_is_hidden_by_limits_that_rule_nothing_out(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - reproducible, not secret
    breaks = 0
    objects = [{name: number} for name in ("a", "bb") for number in (*NUMBERS, None)]
    for _ in range(SCHEMAS_PER_SEED):
        kind = rng.choice([_number_at_the_limits, _map_with_names])
        old, new = (
            {"anyOf": [kind(rng), kind(rng)]} if rng.random() < 0.2 else kind(rng) for _ in "ab"
        )
        accepts_old, accepts_new = Draft202012Validator(old), Draft202012Validator(new)
        validity = {
            (accepts_old.is_valid(value), accepts_new.is_valid(value))
            for value in [*NUMBERS, None, {}, *objects]
        }
        for lost, diff in (((True, False), diff_input), ((False, True), diff_output)):
            if lost in validity:
                breaks += 1
                assert worst(diff(old, new)) is Severity.BREAKING, (diff, old, new)
    assert breaks > SCHEMAS_PER_SEED / 2


def test_a_schema_never_differs_from_itself() -> None:
    rng = random.Random(1)  # noqa: S311 - reproducible, not secret
    for _ in range(SCHEMAS_PER_SEED):
        schema = _random_schema(rng)
        assert diff_input(schema, copy.deepcopy(schema)).changes == ()


# -- the mock, with patterns that Python cannot read ---------------------------------------

# In JavaScript, these are "a" and "b" with a name. Python has another syntax for names.
FOREIGN = {"(?<x>a)": "a", "(?<y>b)": "b"}


def _foreign_schema(rng: random.Random, depth: int = 3) -> dict[str, Any]:
    def part() -> dict[str, Any]:
        return _foreign_schema(rng, depth - 1)

    if not depth or rng.random() < 0.3:
        pattern = {"pattern": rng.choice([*FOREIGN, "c"])}
        return rng.choice([pattern, pattern, {"type": "string"}, {"type": "integer"}, {}])
    names = {rng.choice([*FOREIGN]): part(), "c": part()}
    return rng.choice(
        [
            {"not": part()},
            {"if": part(), "then": part(), "else": part()},
            {"oneOf": [part(), part()]},
            {"anyOf": [part(), part()], "oneOf": [part(), part()]},
            {"allOf": [part(), part()]},
            {"contains": part(), "maxContains": 1, "unevaluatedItems": part()},
            {"items": part()},
            {"$ref": "#/$defs/D"},
            {"not": {"$ref": "#/$defs/D"}},
            {"properties": {"c": part()}, "unevaluatedProperties": False, **part()},
            {"patternProperties": names, "additionalProperties": rng.choice([False, part()])},
        ]
    )


def _as_python(value: Any) -> Any:
    if isinstance(value, list):
        return [_as_python(item) for item in value]
    if isinstance(value, dict):
        return {FOREIGN.get(key, key): _as_python(item) for key, item in value.items()}
    return FOREIGN.get(value, value) if isinstance(value, str) else value


@pytest.mark.parametrize("seed", range(3))
def test_the_mock_never_rejects_a_valid_call_for_a_pattern_it_cannot_read(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 - reproducible, not secret
    texts = ["", "a", "b", "ab", "c", "ac"]
    rejected = 0
    for _ in range(SCHEMAS_PER_SEED):
        schema = {**_foreign_schema(rng), "$defs": {"D": {"not": _foreign_schema(rng, 0)}}}
        problems = _validator(schema)
        meant = Draft202012Validator(_as_python(schema))
        for _ in range(20):
            value: Any = rng.choice(
                [
                    rng.choice([*texts, 1, None]),
                    [rng.choice([*texts, 1]) for _ in range(rng.randint(0, 3))],
                    {name: rng.choice([*texts, 1]) for name in texts if rng.random() < 0.4},
                ]
            )
            if problem := next(problems(value), None):
                rejected += 1
                assert not meant.is_valid(value), (schema, value, problem)
    assert rejected > SCHEMAS_PER_SEED  # It still checks what it can.
