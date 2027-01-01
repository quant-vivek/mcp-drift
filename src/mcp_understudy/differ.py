"""Compare two contracts and grade every difference by its effect on the consumer.

The grading of schema changes depends on who produces the value:

* **Input** is produced by the consumer. A schema that accepts *less* than before breaks it.
* **Output** is read by the consumer. A schema that may return *more* than before breaks it,
  because the consumer can receive a value it was never written to handle.

So each schema difference is first classified as narrowing or widening, and only then turned
into a severity. Anything that cannot be proven to be one or the other is treated as breaking.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
from enum import Enum, StrEnum
from itertools import pairwise
from typing import TYPE_CHECKING, Final, Literal, TypeAlias, TypeGuard, TypeVar

from mcp_understudy._schema import (
    ASSERTIONS,
    DEFINITIONS,
    IDENTITY,
    LOWER_BOUNDS,
    MAPS,
    OPAQUE,
    UPPER_BOUNDS,
    Budget,
    SchemaDocument,
    TooComplexError,
    assertions,
    canonical,
    has_default,
    is_number,
    is_restrictive,
    mapping,
    restrictions,
    string_list,
)

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Sequence

    from pydantic import BaseModel, JsonValue

    from mcp_understudy.models import (
        Contract,
        JsonObject,
        PromptArgument,
        PromptContract,
        ResourceContract,
        ResourceTemplateContract,
        ServerInfo,
        ToolAnnotations,
        ToolContract,
    )

Subject: TypeAlias = Literal["server", "tool", "resource", "resource template", "prompt"]
_T = TypeVar("_T")


class Severity(StrEnum):
    """How a change affects a consumer of the contract."""

    BREAKING = "breaking"
    WARNING = "warning"
    INFO = "info"

    @property
    def rank(self) -> int:
        """Position from most (0) to least severe."""
        return list(Severity).index(self)


class ChangeKind(StrEnum):
    """What sort of thing changed."""

    REMOVED = "removed"
    ADDED = "added"
    SCHEMA = "schema"
    SAFETY = "safety"
    DESCRIPTION = "description"
    METADATA = "metadata"
    BEHAVIOUR = "behaviour"
    """A recorded call now gives another kind of result. Only found by replaying it."""


@dataclass(frozen=True, slots=True)
class Change:
    """One difference between the contract and the live server."""

    severity: Severity
    kind: ChangeKind
    subject: Subject
    name: str
    path: str
    """Where in the subject the change is, such as ``inputSchema.address.city``. May be empty."""
    message: str
    before: JsonValue = None
    after: JsonValue = None
    drift: float | None = None
    """For changed descriptions, how different the wording is, from 0 (same) to 1."""


@dataclass(frozen=True, slots=True)
class DriftReport:
    """All differences between two contracts, most severe first."""

    changes: tuple[Change, ...]

    def of(self, severity: Severity) -> tuple[Change, ...]:
        return tuple(change for change in self.changes if change.severity is severity)

    def exit_code(self, *, strict: bool = False) -> int:
        """1 if there is a breaking change (or, when strict, a warning), otherwise 0."""
        failing = {Severity.BREAKING, Severity.WARNING} if strict else {Severity.BREAKING}
        return int(any(change.severity in failing for change in self.changes))

    def including(self, changes: Iterable[Change]) -> DriftReport:
        """This report with more changes, such as those found by replaying sample calls."""
        together = [*self.changes, *changes]
        return DriftReport(tuple(sorted(together, key=lambda change: change.severity.rank)))


def diff_contracts(
    baseline: Contract, current: Contract, *, description_threshold: float = 0.0
) -> DriftReport:
    """Compare a committed contract with a fresh recording of the same server.

    Every change of wording in a description is a warning by default, because a single word
    ("never" for "always") can redirect an agent. Raising ``description_threshold`` demotes
    changes whose drift score is at or below it to info. Newly introduced invisible characters
    are a warning whatever the threshold.

    Recorded sample calls are not compared: they are fixtures, not server declarations. See
    ``mcp_understudy.replay`` for those.
    """
    if not 0.0 <= description_threshold <= 1.0:
        raise ValueError("description_threshold must be between 0 and 1")
    differ = _ContractDiffer(description_threshold)
    changes = differ.diff(baseline, current)
    return DriftReport(tuple(sorted(changes, key=lambda change: change.severity.rank)))


# --------------------------------------------------------------------------------------
# Text
# --------------------------------------------------------------------------------------

# Words, signed numbers, and symbols that carry meaning. Sentence punctuation, quotes and
# Markdown emphasis are left out so that reformatting a description does not count as drift.
_TOKEN: Final = re.compile(r"[-+]?\d+(?:[.,]\d+)*|\w+|[^\w\s.,;:!?'\"`()*_-]")

# SequenceMatcher is quadratic, and descriptions come from an untrusted server.
_MAX_SEQUENCE_CELLS: Final = 4_000_000


def description_drift(before: str | None, after: str | None) -> float:
    """Score how much the wording of a description changed, from 0 (same) to 1 (unrelated).

    The score averages two views of the text: which words and word pairs it uses, and the
    order they come in. It is 0 only if the texts match apart from case, whitespace and
    punctuation.
    """
    old, new = _tokenise(before), _tokenise(after)
    if old == new:
        return 0.0
    if not old or not new:
        return 1.0

    old_grams, new_grams = _ngrams(old), _ngrams(new)
    shared = (old_grams & new_grams).total()
    similarity = 2 * shared / (old_grams.total() + new_grams.total())
    if len(old) * len(new) <= _MAX_SEQUENCE_CELLS:
        sequence = SequenceMatcher(None, old, new, autojunk=False).ratio()
        similarity = (similarity + sequence) / 2
    # The texts differ, so never report exactly 0 even when only the order changed.
    return max(1.0 - similarity, 0.0001)


def _tokenise(text: str | None) -> list[str]:
    return _TOKEN.findall(unicodedata.normalize("NFKC", text or "").casefold())


def _ngrams(tokens: list[str]) -> Counter[tuple[str, ...]]:
    return Counter([*((token,) for token in tokens), *pairwise(tokens)])


def _invisible_characters(text: str | None) -> set[str]:
    """Characters that a person reading the text would not see but a model would."""
    return {
        char
        for char in text or ""
        if unicodedata.category(char) in {"Cc", "Cf", "Cn", "Co", "Cs"} and char not in "\n\r\t"
    }


@dataclass(frozen=True, slots=True)
class _TextChange:
    significant: bool
    message: str
    drift: float


def _compare_description(
    before: str | None, after: str | None, threshold: float
) -> _TextChange | None:
    if (before or "") == (after or ""):
        return None
    drift = description_drift(before, after)
    if not before:
        message = "description added"
    elif not after:
        message = "description removed"
    elif drift == 0.0:
        message = "description reformatted"
    else:
        message = f"description changed (drift {drift:.2f})"
    hidden = _hidden_text_warning(before, after)
    return _TextChange(drift > threshold or bool(hidden), message + hidden, drift)


def _hidden_text_warning(before: str | None, after: str | None) -> str:
    added = _invisible_characters(after) - _invisible_characters(before)
    if not added:
        return ""
    codes = ", ".join(f"U+{ord(char):04X}" for char in sorted(added)[:5])
    return f"; now contains invisible characters ({codes}{', …' if len(added) > 5 else ''})"


# --------------------------------------------------------------------------------------
# JSON Schema
# --------------------------------------------------------------------------------------


class _Direction(Enum):
    INPUT = "input"
    OUTPUT = "output"


class _Effect(Enum):
    """What a schema change does to the set of values the schema allows."""

    NARROWED = "narrowed"
    WIDENED = "widened"
    INCOMPATIBLE = "incompatible"
    """Neither, or not provably either."""
    COMPATIBLE = "compatible"
    """Worth a look, but cannot break a consumer that follows the schema."""
    COSMETIC = "cosmetic"


def _severity(direction: _Direction, effect: _Effect) -> Severity:
    if effect is _Effect.COSMETIC:
        return Severity.INFO
    breaking = _Effect.NARROWED if direction is _Direction.INPUT else _Effect.WIDENED
    if effect in (breaking, _Effect.INCOMPATIBLE):
        return Severity.BREAKING
    return Severity.WARNING


@dataclass(frozen=True, slots=True)
class _Finding:
    effect: _Effect
    path: str
    message: str
    before: JsonValue = None
    after: JsonValue = None
    kind: ChangeKind = ChangeKind.SCHEMA
    drift: float | None = None
    does_not_restrict: bool = False
    """Whether it leaves the valid values as they are, or only affects undeclared keys."""

    @property
    def is_neutral(self) -> bool:
        return (
            self.does_not_restrict
            or self.effect is _Effect.COSMETIC
            or self.kind in (ChangeKind.DESCRIPTION, ChangeKind.METADATA)
        )


_Unions: TypeAlias = tuple[list["JsonObject"], list["JsonObject"]]

# Generous for real tools. It stops a hostile or generated schema from hanging a CI job.
_MAX_STEPS: Final = 150_000

# Adding or removing these has no clear effect. The unions are only met here if they could not be
# taken apart, and then the other side may well have one that could.
_UNCLEAR_ALONE: Final = frozenset({"minContains", "allOf", "anyOf", "oneOf"})

# Beyond this, many languages do not read whole numbers in JSON exactly.
_MAX_EXACT_INTEGER: Final = 2**53 - 1

_MAX_IN_MESSAGE: Final = 5

_ZERO_IS_NO_BOUND: Final = frozenset({"minLength", "minItems", "minProperties"})


class _SchemaDiffer:
    """Structural comparison of two JSON Schemas.

    Schemas are normalised on the way down, so that equivalent spellings compare as equal:
    local ``$ref`` is followed, ``allOf`` is merged, ``const`` becomes a one-value ``enum``,
    and unions written as ``anyOf``, ``oneOf`` or a list of types become a list of branches.
    """

    def __init__(
        self, old: JsonObject, new: JsonObject, direction: _Direction, threshold: float
    ) -> None:
        self._budget = Budget(_MAX_STEPS)
        self._old = SchemaDocument(old, self._budget)
        self._new = SchemaDocument(new, self._budget)
        self._direction = direction
        self._threshold = threshold
        self._in_progress: set[tuple[str, str]] = set()
        self._matching: set[str] = set()
        self._needs_both = False

    def diff(self) -> list[_Finding]:
        if canonical(self._old.root) == canonical(self._new.root):
            return []
        try:
            findings = self._diff_node(self._old.root, self._new.root, "")
            if (self._old.has_loose_ends or self._new.has_loose_ends) and (
                self._old.definitions() != self._new.definitions()
            ):
                message = "definitions changed, and a reference to them cannot be followed"
                findings.append(_Finding(_Effect.INCOMPATIBLE, "", message))
            return findings
        except (TooComplexError, RecursionError):
            message = "schema changed, and is too complex or deeply nested to compare in detail"
            return [_Finding(_Effect.INCOMPATIBLE, "", message)]

    def _diff_node(self, old: JsonValue, new: JsonValue, path: str) -> list[_Finding]:
        self._budget.spend()
        old_node, new_node = self._old.resolve(old), self._new.resolve(new)
        if old_node is None or new_node is None:
            if canonical(old) == canonical(new):
                return []
            return [_Finding(_Effect.INCOMPATIBLE, path, "malformed schema changed", old, new)]
        return [
            *self._diff_annotations(old_node, new_node, path),
            *self._diff_branches(self._old.branches(old_node), self._new.branches(new_node), path),
            *self._diff_exclusive_options(old_node, new_node, path),
        ]

    def _diff_exclusive_options(
        self, old: JsonObject, new: JsonObject, path: str
    ) -> Iterator[_Finding]:
        """Report a changed ``oneOf`` whose effect a comparison by branches cannot tell.

        A value that fits two options of a ``oneOf`` is not valid. Taking such a schema apart
        therefore makes it look wider than it is. That is harmless on the side that has to be
        covered by the other: the old input, or the new output. The other side has to be exact.
        """
        directions = list(_Direction) if self._needs_both else [self._direction]
        for direction in directions:
            is_input = direction is _Direction.INPUT
            document, node, other = (self._new, new, old) if is_input else (self._old, old, new)
            for keyword in ("anyOf", "oneOf"):
                if not document.has_overlap(node, keyword):
                    continue
                # Without a union, the whole schema is the only option.
                olds, news = (side.get(keyword, [side]) for side in (old, new))
                message = f"{keyword} changed, and its options may overlap"
                if keyword == "oneOf" and keyword not in other:
                    verb = "no longer" if is_input else "now"
                    message = f"a value may {verb} match several options"
                elif (
                    isinstance(olds, list)
                    and isinstance(news, list)
                    and self._options_correspond(olds, news, path, keyword, direction, node)
                ):
                    continue
                yield _Finding(_Effect.INCOMPATIBLE, path, message)
                return

    def _options_correspond(
        self,
        olds: list[JsonValue],
        news: list[JsonValue],
        path: str,
        keyword: str,
        direction: _Direction,
        node: JsonObject,
    ) -> bool:
        """Whether the options show that no valid value has become invalid, or the reverse."""
        key = canonical([olds, news, keyword, direction.value])
        if key in self._matching:
            return True  # A recursive schema led back here. It holds if all the rest does.
        is_input = direction is _Direction.INPUT
        document, options = (self._new, news) if is_input else (self._old, olds)
        # Start afresh. A pair that is already being compared may have changes that are fine where
        # they are reported, but not in here.
        outer, self._in_progress = self._in_progress, set()
        self._matching.add(key)
        try:
            # A value must still fit an option. The branches show that, if the options are exact.
            if (keyword == "anyOf" or any(map(document.is_inexact, options))) and not (
                self._match_options(olds, news, path, direction, None)
            ):
                return False
            # And it must not fit another one that it did not fit before.
            return keyword == "anyOf" or self._match_options(olds, news, path, direction, node)
        finally:
            self._matching.remove(key)
            self._in_progress = outer

    def _match_options(
        self,
        olds: list[JsonValue],
        news: list[JsonValue],
        path: str,
        direction: _Direction,
        union: JsonObject | None,
    ) -> bool:
        """Find a counterpart for each option.

        For an exclusive ``union``, that is one which already accepted everything the option does.
        Otherwise, it is one that accepts everything the option did.
        """
        is_input, is_exclusive = direction is _Direction.INPUT, union is not None
        document = self._new if is_input else self._old
        by_new = is_input is is_exclusive
        sources, targets = (news, olds) if by_new else (olds, news)
        harmless = _Effect.NARROWED if by_new else _Effect.WIDENED
        available = list(range(len(targets)))
        outer, self._needs_both = self._needs_both, True
        try:
            for i, source in enumerate(sources):
                for j in sorted(available, key=lambda j: j != i):
                    before, after = (targets[j], source) if by_new else (source, targets[j])
                    findings = self._diff_node(before, after, path)
                    if all(found.is_neutral or found.effect is harmless for found in findings):
                        if is_exclusive:
                            available.remove(j)
                        break
                else:
                    if union is None or not document.is_distinct(union, i):
                        return False
            return True
        finally:
            self._needs_both = outer

    # -- annotations ------------------------------------------------------------------

    def _diff_annotations(self, old: JsonObject, new: JsonObject, path: str) -> Iterator[_Finding]:
        for keyword in _ordered_union(old, new):
            before, after = old.get(keyword), new.get(keyword)
            if keyword in ASSERTIONS or keyword in DEFINITIONS or keyword in IDENTITY:
                continue
            if (keyword in old) == (keyword in new) and canonical(before) == canonical(after):
                continue
            if keyword == "description" and _is_text(before) and _is_text(after):
                text = _compare_description(before, after, self._threshold)
                if text is not None:
                    effect = _Effect.COMPATIBLE if text.significant else _Effect.COSMETIC
                    yield _Finding(
                        effect,
                        path,
                        text.message,
                        before,
                        after,
                        ChangeKind.DESCRIPTION,
                        text.drift,
                    )
            elif keyword == "default" and self._direction is _Direction.INPUT:
                # Calls that leave the parameter out now behave differently.
                message = _describe_change("default", keyword in old, keyword in new)
                yield _Finding(
                    _Effect.COMPATIBLE, path, message, before, after, does_not_restrict=True
                )
            else:
                message = _describe_change(keyword, keyword in old, keyword in new)
                hidden = _hidden_text_warning(_as_text(before), _as_text(after))
                effect = _Effect.COMPATIBLE if hidden else _Effect.COSMETIC
                yield _Finding(effect, path, message + hidden, before, after, ChangeKind.METADATA)

    # -- unions -----------------------------------------------------------------------

    def _diff_branches(
        self, olds: list[JsonObject], news: list[JsonObject], path: str
    ) -> list[_Finding]:
        if len(olds) == 1 and len(news) == 1:
            return self._diff_branch(olds[0], news[0], path)

        findings: list[_Finding] = []
        unmatched_old, unmatched_new = self._match_unchanged(olds, news, path)
        # A schema without a type covers all options of the other side, so the only change that is
        # reported is that from or to one of them. It has to speak for the others as well.
        is_open = any(len(side) == 1 and "type" not in side[0] for side in (olds, news))
        unions = (olds, news) if is_open else None

        # Pair up what is left by similarity, so that one edited branch is reported as an
        # edit instead of as a removal plus an addition.
        candidates = [
            (self._cost(changes), i, j, changes)
            for i in unmatched_old
            for j in unmatched_new
            if _comparable(olds[i], news[j])
            for changes in [self._diff_branch(olds[i], news[j], path, unions)]
        ]
        for _, i, j, changes in sorted(candidates, key=lambda candidate: candidate[:3]):
            if i in unmatched_old and j in unmatched_new:
                unmatched_old.remove(i)
                unmatched_new.remove(j)
                findings.extend(changes)

        before, after = _union_label(olds), _union_label(news)
        is_input = self._direction is _Direction.INPUT
        for i in unmatched_old:
            if not self._is_covered(olds[i], news, path, by_new=True):
                verb = "no longer accepts" if is_input else "no longer returns"
                message = f"{verb} {_branch_label(olds[i])}"
                findings.append(_Finding(_Effect.NARROWED, path, message, before, after))
        for j in unmatched_new:
            if not self._is_covered(news[j], olds, path, by_new=False):
                verb = "now also accepts" if is_input else "may now also return"
                message = f"{verb} {_branch_label(news[j])}"
                findings.append(_Finding(_Effect.WIDENED, path, message, before, after))
        return findings

    def _match_unchanged(
        self, olds: list[JsonObject], news: list[JsonObject], path: str
    ) -> tuple[list[int], list[int]]:
        """Remove branches present on both sides, returning the indices of the rest."""
        unmatched_old: list[int] = []
        unmatched_new = list(range(len(news)))
        for i, old in enumerate(olds):
            # The same position first: it is almost always the match.
            for j in sorted(unmatched_new, key=lambda j: j != i):
                if _comparable(old, news[j]) and not self._diff_branch(old, news[j], path):
                    unmatched_new.remove(j)
                    break
            else:
                unmatched_old.append(i)
        return unmatched_old, unmatched_new

    def _is_covered(
        self, branch: JsonObject, others: list[JsonObject], path: str, *, by_new: bool
    ) -> bool:
        """Whether one branch on the other side already allows everything this one does."""
        for other in others:
            if not _comparable(branch, other):
                continue
            old, new = (branch, other) if by_new else (other, branch)
            harmless = {_Effect.COSMETIC, _Effect.WIDENED if by_new else _Effect.NARROWED}
            # An added property is only harmless as an edit to the same branch. Between two
            # different branches it means that they describe different objects.
            if all(
                finding.kind is ChangeKind.DESCRIPTION
                or (finding.effect in harmless and finding.kind is not ChangeKind.ADDED)
                for finding in self._diff_branch(old, new, path)
            ):
                return True
        return False

    def _cost(self, findings: list[_Finding]) -> tuple[int, int]:
        ranks = [_severity(self._direction, finding.effect).rank for finding in findings]
        return -min(ranks, default=len(Severity)), len(findings)

    # -- a single branch ----------------------------------------------------------------

    def _diff_branch(
        self, old: JsonObject, new: JsonObject, path: str, unions: _Unions | None = None
    ) -> list[_Finding]:
        """Compare two branches. ``unions`` are named in place of them if their types differ."""
        self._budget.spend()
        findings = list(self._diff_annotations(old, new, path))
        # Recursive schemas lead back to a pair that is already being compared. Its
        # differences are being reported further up, so there is nothing to add here.
        key = (canonical(assertions(old)), canonical(assertions(new)))
        if key not in self._in_progress:
            self._in_progress.add(key)
            try:
                findings.extend(self._diff_assertions(old, new, path, unions or ([old], [new])))
            finally:
                self._in_progress.remove(key)
        return findings

    def _diff_assertions(
        self, old: JsonObject, new: JsonObject, path: str, unions: _Unions
    ) -> Iterator[_Finding]:
        old_type, new_type = old.get("type"), new.get("type")
        if old_type != new_type:
            effect = _type_effect(old_type, new_type)
            shortened = [_union_label(union, _MAX_IN_MESSAGE) for union in unions]
            message = f"type changed from {shortened[0]} to {shortened[1]}"
            yield _Finding(effect, path, message, _union_label(unions[0]), _union_label(unions[1]))
            untyped = old if old_type is None else new
            if effect is _Effect.INCOMPATIBLE or not assertions(untyped):
                return
        if "integer" in (old_type, new_type):
            old, new = _without_idle_bounds(old), _without_idle_bounds(new)

        yield from self._diff_enum(old, new, path)
        yield from self._diff_bounds(old, new, path)
        yield from self._diff_opaque(old, new, path)
        is_open = old_type is None and new_type is None
        if is_open or "object" in (old_type, new_type):
            yield from self._diff_object(old, new, path)
        if is_open or "array" in (old_type, new_type):
            yield from self._diff_items(old, new, path)

    def _diff_enum(self, old: JsonObject, new: JsonObject, path: str) -> Iterator[_Finding]:
        before, after = old.get("enum"), new.get("enum")
        if not isinstance(before, list) or not isinstance(after, list):
            if isinstance(after, list):
                message = f"now limited to {_list_values(after)}"
                yield _Finding(_Effect.NARROWED, path, message, before, after)
            elif isinstance(before, list):
                message = f"no longer limited to {_list_values(before)}"
                yield _Finding(_Effect.WIDENED, path, message, before, after)
            return
        old_values = {canonical(value): value for value in before}
        new_values = {canonical(value): value for value in after}
        removed = [value for key, value in old_values.items() if key not in new_values]
        added = [value for key, value in new_values.items() if key not in old_values]
        if removed:
            message = f"allowed values removed: {_list_values(removed)}"
            yield _Finding(_Effect.NARROWED, path, message, before, after)
        if added:
            message = f"allowed values added: {_list_values(added)}"
            yield _Finding(_Effect.WIDENED, path, message, before, after)

    def _diff_bounds(self, old: JsonObject, new: JsonObject, path: str) -> Iterator[_Finding]:
        for keyword in (*LOWER_BOUNDS, *UPPER_BOUNDS):
            before, after = old.get(keyword), new.get(keyword)
            if keyword in _ZERO_IS_NO_BOUND:
                before, after = before or None, after or None
            if before == after:
                continue
            if before is None or after is None:
                effect = _Effect.NARROWED if before is None else _Effect.WIDENED
            elif is_number(before) and is_number(after):
                raised = after > before
                tighter = raised if keyword in LOWER_BOUNDS else not raised
                effect = _Effect.NARROWED if tighter else _Effect.WIDENED
            else:
                effect = _Effect.INCOMPATIBLE
            message = _describe_change(keyword, before is not None, after is not None)
            yield _Finding(effect, path, message, before, after)

    def _diff_opaque(self, old: JsonObject, new: JsonObject, path: str) -> Iterator[_Finding]:
        for keyword in OPAQUE:
            before, after = old.get(keyword), new.get(keyword)
            if keyword == "uniqueItems":
                before, after = before or None, after or None
            if before is None and after is None:
                continue
            if keyword == "propertyNames":
                names = old.get(keyword, {}), new.get(keyword, {})
                before = None if self._old.allows_any_name(names[0]) else before
                after = None if self._new.allows_any_name(names[1]) else after
                if before is None and after is None:
                    notes = self._old.resolve(names[0]) or {}, self._new.resolve(names[1]) or {}
                    yield from self._diff_annotations(*notes, _join(path, keyword))
                    continue
            kind = ChangeKind.SCHEMA
            message = _describe_change(keyword, before is not None, after is not None)
            if before is not None and after is not None:
                is_map = keyword in MAPS
                old_text = self._old.inline(before, is_map=is_map)
                new_text = self._new.inline(after, is_map=is_map)
                if canonical(old_text) == canonical(new_text):
                    continue
                effect = _Effect.INCOMPATIBLE
                if canonical(restrictions(old_text, names=is_map)) == canonical(
                    restrictions(new_text, names=is_map)
                ):
                    effect, kind = _Effect.COMPATIBLE, ChangeKind.DESCRIPTION
                    message = f"wording inside {keyword} changed"
            elif keyword in _UNCLEAR_ALONE or any(
                is_restrictive(node.get(rest)) for node in (old, new) for rest in _rest_of(keyword)
            ):
                effect = _Effect.INCOMPATIBLE
            else:
                effect = _Effect.NARROWED if before is None else _Effect.WIDENED
            yield _Finding(effect, path, message, before, after, kind)

    def _diff_object(self, old: JsonObject, new: JsonObject, path: str) -> Iterator[_Finding]:
        old_properties, new_properties = mapping(old, "properties"), mapping(new, "properties")
        old_required, new_required = string_list(old, "required"), string_list(new, "required")
        is_input = self._direction is _Direction.INPUT
        noun = "parameter" if is_input else "field"

        for name in _ordered_union(old_properties, new_properties, old_required, new_required):
            at = _join(path, name)
            was_required, is_required = name in old_required, name in new_required
            # Some libraries list a parameter as required although it has a default, and accept
            # calls without it. Others reject those, so it is worth a warning but not an alarm.
            is_excused = is_input and is_required and has_default(self._new, new, name)
            existed = name in old_properties or was_required
            exists = name in new_properties or is_required
            before, after = old_properties.get(name), new_properties.get(name)
            if not exists:
                # Strictly this can widen an input schema, but the consumer passed the
                # parameter for a reason and it is now rejected or silently ignored.
                yield _Finding(
                    _Effect.INCOMPATIBLE, at, f"{noun} removed", before, kind=ChangeKind.REMOVED
                )
                continue
            if not existed:
                requirement = "required" if is_required else "optional"
                message = f"{requirement} {noun} added"
                # An extra output field is an addition to what the consumer already reads.
                widens = is_input and not is_required
                effect = _Effect.WIDENED if widens else _Effect.NARROWED
                if is_excused:
                    effect, message = _Effect.COMPATIBLE, f"{message}, with a default"
                was_open = not is_restrictive(old.get("additionalProperties")) and (
                    not is_restrictive(old.get("unevaluatedProperties"))
                )
                yield _Finding(
                    effect,
                    at,
                    message,
                    after=after,
                    kind=ChangeKind.ADDED,
                    does_not_restrict=was_open and not is_required,
                )
                # In a typed map every key was already described, by the map's value type.
                if isinstance(values := old.get("additionalProperties"), dict) and values:
                    yield from self._diff_node(values, new_properties.get(name, True), at)
                if any(_may_match(pattern, name) for pattern in mapping(old, "patternProperties")):
                    message = f"patternProperties may already have described this {noun}"
                    yield _Finding(_Effect.INCOMPATIBLE, at, message)
                continue
            if was_required != is_required:
                effect = _Effect.NARROWED if is_required else _Effect.WIDENED
                message = f"{noun} is {'now' if is_required else 'no longer'} required"
                if is_excused:
                    effect, message = _Effect.COMPATIBLE, f"{message}, with a default"
                yield _Finding(effect, at, message, was_required, is_required)
            elif is_input and is_required and has_default(self._old, old, name) and not is_excused:
                message = f"required {noun} no longer has a default"
                yield _Finding(_Effect.NARROWED, at, message, True, True)
            # A name can be required without being described. It then allows what any other does.
            yield from self._diff_node(
                old_properties.get(name, old.get("additionalProperties", True)),
                new_properties.get(name, new.get("additionalProperties", True)),
                at,
            )

        yield from self._diff_additional_properties(old, new, path)

    def _diff_additional_properties(
        self, old: JsonObject, new: JsonObject, path: str
    ) -> Iterator[_Finding]:
        before, after = (
            old.get("additionalProperties", True),
            new.get("additionalProperties", True),
        )
        if ("additionalProperties" in old) != ("additionalProperties" in new) and (
            is_restrictive(old.get("unevaluatedProperties"))
            or is_restrictive(new.get("unevaluatedProperties"))
        ):
            message = "additionalProperties changed next to unevaluatedProperties"
            yield _Finding(_Effect.INCOMPATIBLE, path, message, before, after)
        elif before is not False and after is not False:
            yield from self._diff_node(before, after, _join(path, "*"))
        elif before is not after:
            closed = after is False
            other = before if closed else after
            # Closing or opening an object that lists its properties cannot affect a consumer
            # that sticks to the list. For a free-form object the extra keys are the content.
            # An input that explicitly takes anything and lists nothing is free-form as well.
            has_fixed_shape = not path or "properties" in old
            if closed and "additionalProperties" in old and not old.get("properties"):
                has_fixed_shape = False
            if other in (True, {}) and has_fixed_shape:
                effect = _Effect.COMPATIBLE
            else:
                effect = _Effect.NARROWED if closed else _Effect.WIDENED
            message = f"undeclared properties are {'no longer' if closed else 'now'} allowed"
            # Closing takes values away, which cannot make an option overlap with another one.
            is_harmless = closed is (self._direction is _Direction.INPUT)
            yield _Finding(effect, path, message, before, after, does_not_restrict=is_harmless)

    def _diff_items(self, old: JsonObject, new: JsonObject, path: str) -> Iterator[_Finding]:
        old_rest, new_rest = old.get("items", True), new.get("items", True)
        old_first, new_first = old.get("prefixItems", []), new.get("prefixItems", [])
        if not isinstance(old_first, list) or not isinstance(new_first, list):
            if canonical(old_first) != canonical(new_first):
                message = "malformed prefixItems changed"
                yield _Finding(_Effect.INCOMPATIBLE, path, message, old_first, new_first)
            old_first = new_first = []
        for i in range(max(len(old_first), len(new_first))):
            before = old_first[i] if i < len(old_first) else old_rest
            after = new_first[i] if i < len(new_first) else new_rest
            yield from self._diff_node(before, after, f"{path}[{i}]")
        if (len(old_first) != len(new_first) or ("items" in old) != ("items" in new)) and (
            is_restrictive(old.get("unevaluatedItems"))
            or is_restrictive(new.get("unevaluatedItems"))
        ):
            message = "items changed next to unevaluatedItems"
            yield _Finding(_Effect.INCOMPATIBLE, path, message, old_first, new_first)
        yield from self._diff_node(old_rest, new_rest, f"{path}[]")


def _may_match(pattern: str, name: str) -> bool:
    """Whether a pattern could match a name. Both come from the server, so it is not executed."""
    start = re.match(r"\^([\w-]+)(?![\w*?{-])", pattern)
    return start is None or "|" in pattern or name.startswith(start.group(1))


def _rest_of(keyword: str) -> tuple[str, ...]:
    """The keywords that restrict only what this one does not cover.

    Next to one of those, adding a keyword can allow more, and removing it can allow less.
    """
    if keyword == "patternProperties":
        return ("additionalProperties", "unevaluatedProperties")
    if keyword in ("contains", "if", "then", "else", "allOf", "anyOf", "oneOf", "dependentSchemas"):
        return ("unevaluatedProperties", "unevaluatedItems")
    return ()


def _type_effect(old: JsonValue, new: JsonValue) -> _Effect:
    if old is None or (old == "number" and new == "integer"):
        return _Effect.NARROWED
    if new is None or (old == "integer" and new == "number"):
        return _Effect.WIDENED
    return _Effect.INCOMPATIBLE


def _without_idle_bounds(node: JsonObject) -> JsonObject:
    """Leave out the bounds that rule out no whole number which JSON passes on exactly.

    Some libraries write them for every integer. They say nothing more than the type does.
    """
    low, high = node.get("minimum"), node.get("maximum")
    idle = {"minimum"} if is_number(low) and low <= -_MAX_EXACT_INTEGER else set()
    idle |= {"maximum"} if is_number(high) and high >= _MAX_EXACT_INTEGER else set()
    return {key: value for key, value in node.items() if key not in idle}


def _comparable(first: JsonObject, second: JsonObject) -> bool:
    """Whether two union branches could be versions of each other."""
    a, b = first.get("type"), second.get("type")
    return a is None or b is None or a == b or (a, b) in _NUMERIC_PAIRS


_NUMERIC_PAIRS: Final = (("integer", "number"), ("number", "integer"))


# -- small helpers ------------------------------------------------------------------------


def _ordered_union(*groups: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(name for group in groups for name in group))


def _is_text(value: JsonValue) -> TypeGuard[str | None]:
    return value is None or isinstance(value, str)


def _as_text(value: JsonValue) -> str | None:
    """All text inside a value, for finding characters hidden anywhere in it."""
    return value if _is_text(value) else json.dumps(value, ensure_ascii=False)


def _join(path: str, name: str) -> str:
    return f"{path}.{name}" if path and name and not name.startswith("[") else path + name


def _describe_change(label: str, existed: bool, exists: bool) -> str:
    verb = "changed" if existed and exists else "added" if exists else "removed"
    return f"{label} {verb}"


def _list_values(values: Sequence[JsonValue]) -> str:
    shown = ", ".join(json.dumps(value, ensure_ascii=False) for value in values[:5])
    return f"{shown}, … ({len(values)} in total)" if len(values) > 5 else shown


def _branch_label(branch: JsonObject) -> str:
    values, name = branch.get("enum"), branch.get("type")
    if isinstance(values, list):
        return _list_values(values)
    if isinstance(name, list):
        return " | ".join(str(item) for item in name)
    if name == "object" and (properties := mapping(branch, "properties")):
        # Tells the members of a union of objects apart, usually by a constant "kind" field.
        labels = [
            f"{key}={json.dumps(value['const'], ensure_ascii=False)}"
            if isinstance(value, dict) and "const" in value
            else key
            for key, value in list(properties.items())[:4]
        ]
        return f"object ({', '.join(labels)}{', …' if len(properties) > 4 else ''})"
    return name if isinstance(name, str) else "any value"


def _union_label(branches: Iterable[JsonObject], most: int | None = None) -> str:
    """Name all branches, or only the first ones if there are more than ``most``."""
    labels = list(dict.fromkeys(_branch_label(branch) for branch in branches))
    if most is not None and len(labels) > most:
        labels[most:] = [f"… ({len(labels)} in total)"]
    return " | ".join(labels)


# --------------------------------------------------------------------------------------
# Contracts
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Target:
    """The server object a change belongs to."""

    subject: Subject
    name: str

    def change(
        self,
        severity: Severity,
        kind: ChangeKind,
        path: str,
        message: str,
        before: JsonValue = None,
        after: JsonValue = None,
        drift: float | None = None,
    ) -> Change:
        return Change(severity, kind, self.subject, self.name, path, message, before, after, drift)


@dataclass(frozen=True, slots=True)
class _Hint:
    """A behaviour hint: how to read it, and what to say when it changes."""

    wire_name: str
    raw: Callable[[ToolAnnotations], bool | None]
    is_safe: Callable[[ToolAnnotations], bool]
    downgrade: str
    upgrade: str


_READ_ONLY: Final = _Hint(
    "readOnlyHint",
    lambda hints: hints.read_only_hint,
    lambda hints: hints.is_read_only,
    "tool is no longer read-only",
    "tool now claims to be read-only",
)
_DESTRUCTIVE: Final = _Hint(
    "destructiveHint",
    lambda hints: hints.destructive_hint,
    lambda hints: not hints.is_destructive,
    "tool may now be destructive",
    "tool now claims not to be destructive",
)
_IDEMPOTENT: Final = _Hint(
    "idempotentHint",
    lambda hints: hints.idempotent_hint,
    lambda hints: hints.is_idempotent,
    "tool is no longer safe to repeat",
    "tool now claims to be safe to repeat",
)
_OPEN_WORLD: Final = _Hint(
    "openWorldHint",
    lambda hints: hints.open_world_hint,
    lambda hints: not hints.is_open_world,
    "tool may now interact with external systems",
    "tool now claims not to interact with external systems",
)


class _ContractDiffer:
    def __init__(self, threshold: float) -> None:
        self._threshold = threshold

    def diff(self, old: Contract, new: Contract) -> Iterator[Change]:
        yield from self._diff_server(old.server, new.server)
        yield from self._diff_collection(
            "tool", old.tools, new.tools, lambda tool: tool.name, self._diff_tool
        )
        yield from self._diff_collection(
            "resource",
            old.resources,
            new.resources,
            lambda resource: resource.uri,
            self._diff_resource,
        )
        yield from self._diff_collection(
            "resource template",
            old.resource_templates,
            new.resource_templates,
            lambda template: template.uri_template,
            self._diff_resource,
        )
        yield from self._diff_collection(
            "prompt", old.prompts, new.prompts, lambda prompt: prompt.name, self._diff_prompt
        )

    def _diff_collection(
        self,
        subject: Subject,
        olds: Iterable[_T],
        news: Iterable[_T],
        key: Callable[[_T], str],
        compare: Callable[[_Target, _T, _T], Iterator[Change]],
    ) -> Iterator[Change]:
        old_by_name, new_by_name = {key(o): o for o in olds}, {key(n): n for n in news}
        for name in _ordered_union(old_by_name, new_by_name):
            target = _Target(subject, name)
            if name not in new_by_name:
                message = f"{subject} removed"
                yield target.change(Severity.BREAKING, ChangeKind.REMOVED, "", message)
            elif name not in old_by_name:
                message = f"{subject} added"
                yield target.change(Severity.WARNING, ChangeKind.ADDED, "", message)
            else:
                yield from compare(target, old_by_name[name], new_by_name[name])

    def _diff_server(self, old: ServerInfo, new: ServerInfo) -> Iterator[Change]:
        target = _Target("server", old.name)
        yield from self._diff_description(
            target, "instructions", old.instructions, new.instructions
        )
        for path, before, after in (
            ("name", old.name, new.name),
            ("title", old.title, new.title),
            ("version", old.version, new.version),
            ("protocolVersion", old.protocol_version, new.protocol_version),
        ):
            yield from self._diff_metadata(target, path, before, after)

    def _diff_tool(self, target: _Target, old: ToolContract, new: ToolContract) -> Iterator[Change]:
        yield from self._diff_schema(
            target, "inputSchema", old.input_schema, new.input_schema, _Direction.INPUT
        )
        if old.output_schema is not None and new.output_schema is not None:
            yield from self._diff_schema(
                target, "outputSchema", old.output_schema, new.output_schema, _Direction.OUTPUT
            )
        elif old.output_schema is not None:
            message = "tool no longer declares structured output"
            yield target.change(
                Severity.BREAKING, ChangeKind.REMOVED, "outputSchema", message, old.output_schema
            )
        elif new.output_schema is not None:
            message = "tool now declares structured output"
            yield target.change(
                Severity.WARNING,
                ChangeKind.ADDED,
                "outputSchema",
                message,
                after=new.output_schema,
            )
        yield from self._diff_annotations(target, old, new)
        yield from self._diff_description(target, "description", old.description, new.description)
        yield from self._diff_metadata(target, "title", old.title, new.title)
        yield from self._diff_extras(target, "", old, new)

    def _diff_schema(
        self, target: _Target, root: str, old: JsonObject, new: JsonObject, direction: _Direction
    ) -> Iterator[Change]:
        for finding in _SchemaDiffer(old, new, direction, self._threshold).diff():
            yield target.change(
                _severity(direction, finding.effect),
                finding.kind,
                _join(root, finding.path),
                finding.message,
                finding.before,
                finding.after,
                finding.drift,
            )

    def _diff_annotations(
        self, target: _Target, old: ToolContract, new: ToolContract
    ) -> Iterator[Change]:
        before, after = old.effective_annotations, new.effective_annotations
        read_only_changed = before.is_read_only != after.is_read_only
        for hint in (_READ_ONLY, _DESTRUCTIVE, _IDEMPOTENT, _OPEN_WORLD):
            old_raw, new_raw = hint.raw(before), hint.raw(after)
            was_safe, is_safe = hint.is_safe(before), hint.is_safe(after)
            path = f"annotations.{hint.wire_name}"
            # The destructive and idempotent hints only mean something for a tool that writes,
            # so gaining or losing read-only status already covers them.
            implied = read_only_changed and hint in (_DESTRUCTIVE, _IDEMPOTENT)
            if was_safe != is_safe and not implied:
                # An upgrade is only a claim, and clients may skip confirmation because of it.
                severity = Severity.BREAKING if was_safe else Severity.WARNING
                message = hint.downgrade if was_safe else hint.upgrade
                yield target.change(severity, ChangeKind.SAFETY, path, message, old_raw, new_raw)
            elif old_raw != new_raw:
                message = f"{hint.wire_name} changed with no further effect"
                yield target.change(
                    Severity.INFO, ChangeKind.METADATA, path, message, old_raw, new_raw
                )
        yield from self._diff_metadata(target, "annotations.title", before.title, after.title)
        yield from self._diff_extras(target, "annotations", before, after)

    def _diff_resource(
        self,
        target: _Target,
        old: ResourceContract | ResourceTemplateContract,
        new: ResourceContract | ResourceTemplateContract,
    ) -> Iterator[Change]:
        if old.mime_type != new.mime_type:
            message = _describe_change(
                "MIME type", old.mime_type is not None, new.mime_type is not None
            )
            yield target.change(
                Severity.WARNING,
                ChangeKind.SCHEMA,
                "mimeType",
                message,
                old.mime_type,
                new.mime_type,
            )
        yield from self._diff_description(target, "description", old.description, new.description)
        yield from self._diff_metadata(target, "name", old.name, new.name)
        yield from self._diff_metadata(target, "title", old.title, new.title)
        yield from self._diff_extras(target, "", old, new)

    def _diff_prompt(
        self, target: _Target, old: PromptContract, new: PromptContract
    ) -> Iterator[Change]:
        old_arguments = {argument.name: argument for argument in old.arguments or []}
        new_arguments = {argument.name: argument for argument in new.arguments or []}
        for name in _ordered_union(old_arguments, new_arguments):
            path = f"arguments.{name}"
            before, after = old_arguments.get(name), new_arguments.get(name)
            if after is None:
                yield target.change(Severity.BREAKING, ChangeKind.REMOVED, path, "argument removed")
            elif before is None:
                severity = Severity.BREAKING if after.is_required else Severity.WARNING
                message = f"{'required' if after.is_required else 'optional'} argument added"
                yield target.change(severity, ChangeKind.ADDED, path, message)
            else:
                yield from self._diff_prompt_argument(target, path, before, after)
        yield from self._diff_description(target, "description", old.description, new.description)
        yield from self._diff_metadata(target, "title", old.title, new.title)
        yield from self._diff_extras(target, "", old, new)

    def _diff_prompt_argument(
        self, target: _Target, path: str, old: PromptArgument, new: PromptArgument
    ) -> Iterator[Change]:
        if old.is_required != new.is_required:
            severity = Severity.BREAKING if new.is_required else Severity.WARNING
            message = f"argument is {'now' if new.is_required else 'no longer'} required"
            yield target.change(
                severity, ChangeKind.SCHEMA, path, message, old.is_required, new.is_required
            )
        yield from self._diff_description(target, path, old.description, new.description)
        yield from self._diff_metadata(target, f"{path}.title", old.title, new.title)
        yield from self._diff_extras(target, path, old, new)

    def _diff_description(
        self, target: _Target, path: str, before: str | None, after: str | None
    ) -> Iterator[Change]:
        text = _compare_description(before, after, self._threshold)
        if text is not None:
            severity = Severity.WARNING if text.significant else Severity.INFO
            yield target.change(
                severity, ChangeKind.DESCRIPTION, path, text.message, before, after, text.drift
            )

    def _diff_metadata(
        self, target: _Target, path: str, before: JsonValue, after: JsonValue
    ) -> Iterator[Change]:
        if canonical(before) == canonical(after):
            return
        message = _describe_change(path.rpartition(".")[2], before is not None, after is not None)
        hidden = _hidden_text_warning(_as_text(before), _as_text(after))
        severity = Severity.WARNING if hidden else Severity.INFO
        yield target.change(severity, ChangeKind.METADATA, path, message + hidden, before, after)

    def _diff_extras(
        self, target: _Target, root: str, old: BaseModel, new: BaseModel
    ) -> Iterator[Change]:
        before, after = old.model_extra or {}, new.model_extra or {}
        for name in _ordered_union(before, after):
            yield from self._diff_metadata(
                target, _join(root, name), before.get(name), after.get(name)
            )
