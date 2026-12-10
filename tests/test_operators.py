"""Operator semantics -- Rule Language §1.4."""

from __future__ import annotations

import pytest

from app.features import MISSING
from app.rules import OPS, eval_condition


ALL_OPS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any")


@pytest.mark.parametrize("op", ALL_OPS)
def test_missing_and_null_are_false(op):
    assert OPS[op](MISSING, 1) is False
    assert OPS[op](None, 1) is False


def test_is_missing():
    assert OPS["is_missing"](MISSING, None) is True
    assert OPS["is_missing"](None, None) is True
    assert OPS["is_missing"](0, None) is False
    assert OPS["is_missing"]("", None) is False


def test_eq_is_strictly_typed():
    assert OPS["eq"](1, 1) is True
    assert OPS["eq"](1, True) is False       # bool is not int
    assert OPS["eq"](True, True) is True
    assert OPS["eq"](7000, "7000") is False  # int is not str
    assert OPS["eq"]("7000", "7000") is True
    assert OPS["eq"](1, 1.0) is False        # int is not float
    assert OPS["eq"](1.0, 1.0) is True


def test_neq_is_strictly_typed():
    assert OPS["neq"](1, 2) is True
    # A type mismatch is false for every operator, neq included.
    assert OPS["neq"](1, True) is False
    assert OPS["neq"](True, 1) is False
    assert OPS["neq"]("a", "A") is True      # case sensitive
    assert OPS["neq"]("a", " a") is True     # no trimming
    assert OPS["neq"](1, 1) is False


def test_numeric_comparisons_need_numbers():
    assert OPS["gt"](5, 4) is True
    assert OPS["gte"](5, 5) is True
    assert OPS["lt"](4, 5) is True
    assert OPS["lte"](5, 5) is True
    assert OPS["gt"]("5", 4) is False        # str is not a number
    assert OPS["gt"](True, 0) is False       # bool is not a number
    assert OPS["gt"](5, "4") is False        # the value must be a number too


def test_in_and_not_in():
    assert OPS["in"](1, [1, 2]) is True
    assert OPS["in"](1, [2, 3]) is False
    assert OPS["in"](1, ["1", 2]) is False   # an element of another type never equals
    assert OPS["in"](True, [1]) is False     # bool is not int
    assert OPS["in"](1, []) is False        # empty array
    assert OPS["not_in"](1, []) is True
    assert OPS["not_in"](1, [1]) is False
    # An element of another type never equals the fact, so not_in holds.
    assert OPS["not_in"](True, [1]) is True
    # But a fact of a type the operator's value does not accept is false.
    assert OPS["not_in"]("x", 1) is False


def test_contains_any():
    assert OPS["contains_any"]("Cash out", ["cash"]) is True    # case insensitive
    assert OPS["contains_any"]("CASH", ["cash"]) is True
    assert OPS["contains_any"]("nothing", ["cash"]) is False
    assert OPS["contains_any"]("anything", [""]) is True         # empty string matches
    assert OPS["contains_any"]("anything", []) is False          # empty array
    assert OPS["contains_any"](5, ["5"]) is False                # fact must be a string


def test_contains_any_is_nfc_normalised():
    composed = "café"
    decomposed = "café"
    assert OPS["contains_any"](composed, [decomposed]) is True
    assert OPS["contains_any"](decomposed, [composed]) is True


def test_eval_condition_groups():
    ctx = _Ctx({"x": 5})
    assert eval_condition({"all": []}, ctx) is True
    assert eval_condition({"any": []}, ctx) is False
    assert eval_condition({"all": [{"fact": "x", "op": "gte", "value": 5}]}, ctx) is True
    assert eval_condition({"any": [{"fact": "x", "op": "gt", "value": 9}]}, ctx) is False
    assert eval_condition({"not": {"fact": "x", "op": "gt", "value": 9}}, ctx) is True


def test_not_inverts_a_missing_fact():
    ctx = _Ctx({})
    leaf = {"fact": "nope", "op": "neq", "value": 1}
    assert eval_condition(leaf, ctx) is False
    assert eval_condition({"not": leaf}, ctx) is True

    leaf = {"fact": "nope", "op": "not_in", "value": [1]}
    assert eval_condition(leaf, ctx) is False
    assert eval_condition({"not": leaf}, ctx) is True


class _Ctx:
    def __init__(self, values):
        self._values = values

    def read_fact(self, name):
        return self._values.get(name, MISSING)
