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

from helpers import diff_input, diff_output, worst
from mcp_understudy import Severity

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


def test_a_schema_never_differs_from_itself() -> None:
    rng = random.Random(1)  # noqa: S311 - reproducible, not secret
    for _ in range(SCHEMAS_PER_SEED):
        schema = _random_schema(rng)
        assert diff_input(schema, copy.deepcopy(schema)).changes == ()
