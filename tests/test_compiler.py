"""The compiler test set.

Corpus 1 -- the Night 0 rule texts, whose official compiled form is stated in
Rule Language §1.7.
Corpus 2 -- hand-written texts covering every operator, boundary word,
grouping form, list form, type-named value, empty list and undefined concept.
Corpus 3 -- negative tests: texts that must fail to compile.
"""

from __future__ import annotations

import json

import pytest

from app.compiler import (
    CompilationError,
    compile_rule_text,
    compile_ruleset,
    validate_compiled,
)
from app.parser import parse_rule

OUT = "approve it with no fraud reason and keep checking the rest"


def rule_text(condition: str, outcome: str = OUT) -> str:
    return "If %s, %s." % (condition, outcome)


# --------------------------------------------------------------------------
# Corpus 1 -- the Night 0 rule texts
# --------------------------------------------------------------------------

NIGHT0_R1 = (
    "If the customer's SIM was swapped 60 minutes ago or less, and it's a "
    "transfer to a payee they have never paid before, and on top of both of "
    "those either the amount is 50000 Taka or more or the account has already "
    "sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments "
    "or bill payments) in the 10 minutes before this one, then decline it as "
    "an account takeover, freeze the account, and don't check any further rules."
)

NIGHT0_R2_02 = (
    "Decline it as an account takeover and freeze the account when three "
    "things come together: the customer's latest SIM swap was 60 minutes ago "
    "or less, it's a transfer to a payee this customer has never paid before, "
    "and either the amount is at least 50000 Taka or this account already made "
    "at least 1 outgoing payment (a transfer, MFS cash-out, card payment or "
    "bill payment) in the 10 minutes before this one. Once that matches, don't "
    "check any further rules."
)

NIGHT0_R2_03 = (
    "If the customer has failed to log in 2 or more times in the 45 minutes "
    "before this event, and their SIM was swapped 60 minutes ago or less, hold "
    "it for the analysts as an account takeover, and keep checking the rest."
)

EXPECTED_WHEN = {
    "R-ATO-02": {
        "all": [
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            {"fact": "counterparty.is_new", "op": "eq", "value": True},
            {
                "any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]
            },
        ]
    },
    "R-ATO-03": {
        "all": [
            {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
            {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
        ]
    },
}


def test_night0_r1_compiles_to_the_official_form():
    got = parse_rule(NIGHT0_R1)
    assert got["when"] == EXPECTED_WHEN["R-ATO-02"]
    assert got["then"] == {
        "decision": "DECLINE",
        "reason": "ACCOUNT_TAKEOVER",
        "freeze": True,
    }
    assert got["stop"] is True


def test_night0_r2_02_compiles_to_the_official_form():
    got = parse_rule(NIGHT0_R2_02)
    assert got["when"] == EXPECTED_WHEN["R-ATO-02"]
    assert got["then"]["decision"] == "DECLINE"
    assert got["then"]["reason"] == "ACCOUNT_TAKEOVER"
    assert got["then"]["freeze"] is True
    assert got["stop"] is True


def test_night0_r2_03_compiles_to_the_official_form():
    got = parse_rule(NIGHT0_R2_03)
    assert got["when"] == EXPECTED_WHEN["R-ATO-03"]
    assert got["then"]["decision"] == "HOLD"
    assert got["then"]["reason"] == "ACCOUNT_TAKEOVER"
    assert got["then"]["freeze"] is False
    assert got["stop"] is False


def test_night0_rulesets_compile_with_no_unknown_facts():
    rs = {
        "version": "R-1",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [{"id": "R-ATO-02", "priority": 10, "enabled": True, "text": NIGHT0_R1}],
    }
    compiled = compile_ruleset(rs)
    assert compiled.unknown_facts == set()
    assert compiled.rules[0].when == EXPECTED_WHEN["R-ATO-02"]


# --------------------------------------------------------------------------
# Corpus 2 -- the hand-written texts
# --------------------------------------------------------------------------

# (condition, expected leaf)
LEAF_CASES = [
    # boundaries
    ("the amount is 50000 or more", {"fact": "event.amount", "op": "gte", "value": 50000}),
    ("the amount is at least 50000", {"fact": "event.amount", "op": "gte", "value": 50000}),
    ("the amount is no more than 50000", {"fact": "event.amount", "op": "lte", "value": 50000}),
    ("the amount is 50000 or less", {"fact": "event.amount", "op": "lte", "value": 50000}),
    ("the amount is more than 50000", {"fact": "event.amount", "op": "gt", "value": 50000}),
    ("the amount is less than 50000", {"fact": "event.amount", "op": "lt", "value": 50000}),
    # equality
    ('the rail is not equal to "NPSB"', {"fact": "event.rail", "op": "neq", "value": "NPSB"}),
    ('the rail is something other than "NPSB"',
     {"fact": "event.rail", "op": "neq", "value": "NPSB"}),
    # lists
    ('the rail is one of "NPSB", "RTGS"',
     {"fact": "event.rail", "op": "in", "value": ["NPSB", "RTGS"]}),
    ('the rail is none of these: "BD"',
     {"fact": "event.rail", "op": "not_in", "value": ["BD"]}),
    ("the rail is none of an empty list of values, which is never true",
     {"fact": "event.rail", "op": "not_in", "value": []}),
    ("the rail is one of an empty list of values, which is never true",
     {"fact": "event.rail", "op": "in", "value": []}),
    ('the memo contains any of these, ignoring case: "Cash", "Bonus"',
     {"fact": "event.memo", "op": "contains_any", "value": ["Cash", "Bonus"]}),
    # missing
    ("the memo is missing or null", {"fact": "event.memo", "op": "is_missing"}),
    # implied values
    ("elderly customers", {"fact": "event.customer.segment", "op": "eq", "value": "ELDERLY"}),
    ("sent by RTGS", {"fact": "event.rail", "op": "eq", "value": "RTGS"}),
    ("aged 60 or more", {"fact": "event.customer.age_band", "op": "eq", "value": "60+"}),
    # type-named values
    ('the customer segment equals the string "7000"',
     {"fact": "event.customer.segment", "op": "eq", "value": "7000"}),
    ("the counterparty is new equals the number 1",
     {"fact": "counterparty.is_new", "op": "eq", "value": 1}),
    # undefined concepts
    ("the risk score is more than 70", {"fact": "f.risk_score", "op": "gt", "value": 70}),
]


@pytest.mark.parametrize("condition,expected", LEAF_CASES)
def test_leaf_corpus(condition, expected):
    got = parse_rule(rule_text(condition))
    assert got["when"] == expected, condition


# (condition, expected fact name)
FACT_CASES = [
    ("the number of outgoing payments (transfers, MFS cash-outs, card payments "
     "or bill payments) from the same account in the 10 minutes before this one",
     "f.out_count_10m"),
    ("the number of different MFS agents used by the same account in the 90 "
     "minutes before this one, including this one", "f.agents_90m"),
    ("the number of different accounts that sent money to the same payee in the "
     "15 minutes before this one, including this one", "f.senders_15m"),
    ("the number of different accounts that sent money to the same payee in the "
     "30 minutes before this one, including this one", "f.cp_senders_30m"),
    ("the number of different accounts that sent money to the same payee in the "
     "60 minutes before this one, including this one", "f.senders_to_cp_60m"),
    ("the number of different accounts that paid the same payee in the 60 "
     "minutes before this one", "f.payers_60m"),
    ("the total of outgoing payments (transfers, MFS cash-outs, card payments "
     "or bill payments) from the same account in the 30 minutes before this one",
     "f.out_sum_30m"),
    ("the total of outgoing payments (transfers, MFS cash-outs, card payments "
     "or bill payments) from the same account in the 30 minutes before this one, "
     "including this one", "f.out_sum_30m_inc"),
    ("the largest card payment of the same card in the 120 minutes before this "
     "one, including this one", "f.card_max_120m"),
    ("the largest card payment of the same card in the 30 minutes before this "
     "one", "f.card_max_30m"),
    ("the number of MFS cash-outs of the same customer in the 60 minutes before "
     "this one", "f.cash_count_60m"),
    ("the number of MFS cash-outs of the same account in the 10 minutes before "
     "this one", "f.cashouts_10m"),
    ("the number of failed logins of the same customer in the 25 minutes before "
     "this one", "f.failed_25m"),
    ("the number of failed logins of the same customer in the 45 minutes before "
     "this one", "f.failed_logins_45m"),
    ("the number of outgoing payments (transfers, MFS cash-outs, card payments "
     "or bill payments) of the same account in the 60 minutes before this one",
     "f.out_cnt_60m"),
    ("the number of outgoing payments (transfers, MFS cash-outs, card payments "
     "or bill payments) of the same account in the 25 minutes before this one",
     "f.out_count_25m"),
    ("the number of transfers of the same device of at least 10000 in the 60 "
     "minutes before this one", "f.dev_big_60m"),
    ("the number of different customers on the same device in the 60 minutes "
     "before this one", "f.dev_people_60m"),
    ("the number of different devices used by the same customer in the 60 "
     "minutes before this one", "f.devices_60m"),
    ("the memo of the last transfer of the same account", "f.last_memo"),
    ("the memo of the last outgoing payment of the same account",
     "f.last_out_memo"),
    # undefined windows -> an unknown fact
    ("the number of outgoing payments (transfers, MFS cash-outs, card payments "
     "or bill payments) in the 40 minutes before this one", "f.out_count_40m"),
    ("the number of failed logins of the same customer in the 15 minutes before "
     "this one", "f.failed_logins_15m"),
]


@pytest.mark.parametrize("condition,fact", FACT_CASES)
def test_feature_corpus(condition, fact):
    got = parse_rule(rule_text(condition))
    leaf = got["when"]
    if "all" in leaf:
        leaf = leaf["all"][0]
    if "any" in leaf:
        leaf = leaf["any"][0]
    assert leaf["fact"] == fact, condition


def test_minutes_since_family():
    got = parse_rule(rule_text(
        "the customer's SIM was swapped 60 minutes ago or less"))
    assert got["when"] == {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60}

    got = parse_rule(rule_text(
        "the customer's SIM was swapped 60 minutes ago or more"))
    assert got["when"] == {"fact": "f.mins_since_sim_swap", "op": "gte", "value": 60}

    got = parse_rule(rule_text(
        "how many minutes since the last SIM swap of the same customer"))
    assert got["when"]["fact"] == "f.mins_since_sim_swap"


# --------------------------------------------------------------------------
# Grouping
# --------------------------------------------------------------------------

def test_grouping_forms():
    a = "the amount is 50000 or more"
    b = "the rail is one of \"NPSB\", \"RTGS\""
    c = "the memo is missing or null"

    got = parse_rule(rule_text("both %s and %s" % (a, b)))
    assert got["when"] == {
        "all": [
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {"fact": "event.rail", "op": "in", "value": ["NPSB", "RTGS"]},
        ]
    }

    got = parse_rule(rule_text("either %s or %s" % (a, b)))
    assert got["when"] == {
        "any": [
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {"fact": "event.rail", "op": "in", "value": ["NPSB", "RTGS"]},
        ]
    }

    got = parse_rule(rule_text("all of these: %s, %s" % (a, b)))
    assert got["when"] == {
        "all": [
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {"fact": "event.rail", "op": "in", "value": ["NPSB", "RTGS"]},
        ]
    }

    got = parse_rule(rule_text("any one of these: %s, %s" % (a, b)))
    assert got["when"] == {
        "any": [
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {"fact": "event.rail", "op": "in", "value": ["NPSB", "RTGS"]},
        ]
    }

    got = parse_rule(rule_text("three things come together: %s, %s, %s" % (a, b, c)))
    assert got["when"] == {
        "all": [
            {"fact": "event.amount", "op": "gte", "value": 50000},
            {"fact": "event.rail", "op": "in", "value": ["NPSB", "RTGS"]},
            {"fact": "event.memo", "op": "is_missing"},
        ]
    }


def test_empty_group_is_always_true():
    got = parse_rule(rule_text(
        "all of an empty list of conditions are met, which is always true"))
    assert got["when"] == {"all": []}


def test_not_over_a_whole_group():
    got = parse_rule(rule_text(
        "it is not the case that the amount is 50000 or more"))
    assert got["when"] == {
        "not": {"fact": "event.amount", "op": "gte", "value": 50000}
    }

    got = parse_rule(rule_text(
        "it is not the case that both the amount is 50000 or more and the memo "
        "is missing or null"))
    assert "not" in got["when"]
    assert "all" in got["when"]["not"]


# --------------------------------------------------------------------------
# Outcomes
# --------------------------------------------------------------------------

OUTCOME_CASES = [
    ("approve it with no fraud reason and keep checking the rest",
     "APPROVE", "NONE", False, False),
    ("hold it for the analysts as card testing and keep checking the rest",
     "HOLD", "CARD_TESTING", False, False),
    ("decline it as a social engineering scam and freeze the account and don't "
     "check any further rules", "DECLINE", "SOCIAL_ENGINEERING_SCAM", True, True),
    ("decline it as a dormant reactivation and keep checking the rest",
     "DECLINE", "DORMANT_REACTIVATION", False, False),
    ("decline it as mule activity and keep checking the rest",
     "DECLINE", "MULE_ACTIVITY", False, False),
    ("decline it as an account takeover and keep checking the rest",
     "DECLINE", "ACCOUNT_TAKEOVER", False, False),
]


@pytest.mark.parametrize("outcome,decision,reason,freeze,stop", OUTCOME_CASES)
def test_outcome_corpus(outcome, decision, reason, freeze, stop):
    got = parse_rule("If the amount is 50000 or more, %s." % outcome)
    assert got["then"]["decision"] == decision
    assert got["then"]["reason"] == reason
    assert got["then"]["freeze"] is freeze
    assert got["stop"] is stop


# --------------------------------------------------------------------------
# Corpus 3 -- negative tests
# --------------------------------------------------------------------------

NEGATIVE_CASES = [
    # a mixed and/or at one level
    "If the amount is 50000 or more and the memo is missing or null or the rail "
    "is one of \"NPSB\", approve it with no fraud reason and keep checking the rest.",
    # a forbidden boundary word
    "If the amount is over 50000, approve it with no fraud reason and keep "
    "checking the rest.",
    # a missing outcome
    "If the amount is 50000 or more, keep checking the rest.",
    # a missing stop
    "If the amount is 50000 or more, approve it with no fraud reason.",
    # freeze on an APPROVE rule
    "If the amount is 50000 or more, approve it with no fraud reason, freeze the "
    "account, and keep checking the rest.",
    # a condition with no clause at all
    "If , approve it with no fraud reason and keep checking the rest.",
]


@pytest.mark.parametrize("text", NEGATIVE_CASES)
def test_negative_corpus(text):
    with pytest.raises(Exception):
        compile_rule_text(text)


def test_disabled_rule_that_fails_is_skipped():
    rs = {
        "version": "T",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-BAD", "priority": 10, "enabled": False,
             "text": "If the amount is over 50000, approve it with no fraud reason "
                     "and keep checking the rest."},
            {"id": "R-OK", "priority": 20, "enabled": True,
             "text": "If the amount is 50000 or more, approve it with no fraud "
                     "reason and keep checking the rest."},
        ],
    }
    compiled = compile_ruleset(rs)
    assert [r.id for r in compiled.rules] == ["R-OK"]


def test_an_enabled_rule_that_fails_fails_the_ruleset():
    rs = {
        "version": "T",
        "default": {"decision": "APPROVE", "reason": "NONE"},
        "rules": [
            {"id": "R-BAD", "priority": 10, "enabled": True,
             "text": "If the amount is over 50000, approve it with no fraud reason "
                     "and keep checking the rest."},
        ],
    }
    with pytest.raises(CompilationError):
        compile_ruleset(rs)


def test_the_number_cross_check_catches_a_wrong_window():
    """A rule that says 40 minutes cannot compile to f.out_count_40m."""
    text = (
        "If the number of outgoing payments (transfers, MFS cash-outs, card "
        "payments or bill payments) from the same account in the 40 minutes "
        "before this one is 1 or more, approve it with no fraud reason and keep "
        "checking the rest."
    )
    # The unknown feature is legal; the number 40 lives in the fact name.
    got, unknown = compile_rule_text(text)
    assert "f.out_count_40m" in unknown


def test_the_number_cross_check_rejects_a_mismatched_compiled_rule():
    """The cross-check is a safety net: a compiled rule whose numbers do not
    match the text is refused even when the text itself parses."""
    text = ("If the amount is 50000 or more, approve it with no fraud reason "
            "and keep checking the rest.")
    compiled = {
        "when": {"fact": "event.amount", "op": "gte", "value": 40000},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }
    with pytest.raises(CompilationError):
        validate_compiled(text, compiled, set())


def test_the_string_cross_check_rejects_a_mismatched_compiled_rule():
    text = ('If the rail is one of "NPSB", approve it with no fraud reason '
            'and keep checking the rest.')
    compiled = {
        "when": {"fact": "event.rail", "op": "in", "value": ["RTGS"]},
        "then": {"decision": "APPROVE", "reason": "NONE", "freeze": False},
        "stop": False,
    }
    with pytest.raises(CompilationError):
        validate_compiled(text, compiled, set())
