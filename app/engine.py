"""The money pipeline, the ledger and the analyst verdicts.

Pure logic: the engine is handed a session-like object and returns a
``(status, body)`` pair.  No I/O, no HTTP.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .compiler import CompilationError, compile_ruleset, compile_ruleset_hybrid
from .features import FeatureCtx, MISSING, parse_ts
from .rules import EvalResult, build_facts, evaluate, make_explanation
from .tables import MONEY_IN, MONEY_OUT

# --------------------------------------------------------------------------
# The ACK
# --------------------------------------------------------------------------

ACK_BODY: Dict[str, Any] = {
    "decision": "ACK",
    "reason_codes": ["NONE"],
    "matched_rules": [],
    "actions": [],
}


def ack() -> Dict[str, Any]:
    """A fresh ACK body (never share the mutable dict)."""
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


# --------------------------------------------------------------------------
# The ledger
# --------------------------------------------------------------------------

@dataclass
class AccountState:
    account_id: str
    customer_id: str
    balance: int


@dataclass
class Hold:
    seq: int
    account_id: str
    amount: int
    receiver: Optional[str]
    open: bool = True


@dataclass
class Ledger:
    accounts: Dict[str, AccountState] = field(default_factory=dict)
    holds: Dict[int, Hold] = field(default_factory=dict)
    frozen: set = field(default_factory=set)
    fraud_payees: set = field(default_factory=set)
    hold_capacity_per_hour: int = 0
    capacity_used: Dict[Tuple[str, int], int] = field(default_factory=dict)

    def available(self, account_id: str) -> int:
        acc = self.accounts.get(account_id)
        return 0 if acc is None else acc.balance


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

def apply_config(session, config: dict) -> None:
    """Install a SESSION_START's config onto the session."""
    accounts: Dict[str, AccountState] = {}
    for raw in config.get("accounts") or []:
        acc = AccountState(
            account_id=raw["account_id"],
            customer_id=raw.get("customer_id", ""),
            balance=raw["balance"],
        )
        accounts[acc.account_id] = acc
    session.ledger = Ledger(
        accounts=accounts,
        hold_capacity_per_hour=config.get("hold_capacity_per_hour", 0),
    )
    session.config = config
    session.gap_timeout_ms = config.get("gap_timeout_ms", 1500)


def compile_and_set_ruleset(session, rules_json: Any) -> bool:
    """Compile a ruleset and install it.  Returns False on failure.

    On failure the *previous* ruleset stays in force: a failed RULES_UPDATE
    must not disturb the rules that are already running.  A failed
    SESSION_START has no previous ruleset, so the session stays on
    default-only evaluation.
    """
    try:
        compiled = compile_ruleset(rules_json)
    except CompilationError:
        return False
    session.ruleset_json = rules_json if isinstance(rules_json, dict) else None
    session.ruleset = compiled
    return True


# --------------------------------------------------------------------------
# The hybrid compiler
# --------------------------------------------------------------------------

# The compiler the service uses.  It is created lazily, so importing the
# module does no I/O, and it is shared by every session.
_COMPILER: Any = None


def get_compiler():
    """The shared rule compiler (the LLM one, with the parser as its
    fallback)."""
    global _COMPILER
    if _COMPILER is None:
        from .llm import GeminiCompiler, load_llm_config

        _COMPILER = GeminiCompiler(load_llm_config())
    return _COMPILER


def set_compiler(compiler) -> None:
    """Replace the shared compiler (the tests use this)."""
    global _COMPILER
    _COMPILER = compiler


def apply_precompiled(session, rules_json: Any, compiled) -> bool:
    """Install an already-compiled ruleset.  Returns False on failure.

    This is the twin of :func:`compile_and_set_ruleset`, for the case where
    the rules were compiled ahead of time by the hybrid compiler.
    """
    if compiled is None:
        return False
    session.ruleset_json = rules_json if isinstance(rules_json, dict) else None
    session.ruleset = compiled
    return True


async def precompile_ruleset(session, event: dict) -> None:
    """Compile a ruleset with the hybrid compiler, ahead of the event.

    The result is parked on the session as ``pending_compile``, a three-state
    value:

        None              -- not attempted (the sync path will compile)
        (True, ruleset)   -- compiled successfully
        (False, None)     -- the compile failed

    A plain ``Optional[CompiledRuleset]`` could not tell "not attempted"
    from "attempted and failed", and a failed compile must still produce a
    422.
    """
    etype = event.get("type")
    if etype == "SESSION_START":
        config = event.get("config")
        rules_json = config.get("rules") if isinstance(config, dict) else None
    elif etype == "RULES_UPDATE":
        rules_json = event.get("rules")
    else:
        return

    compiler = get_compiler()
    try:
        compiled = await compile_ruleset_hybrid(rules_json, compiler)
    except CompilationError:
        session.pending_compile = (False, None)
        return
    except Exception:  # pragma: no cover - defensive
        session.pending_compile = (False, None)
        return
    session.pending_compile = (True, compiled)


async def process_event_async(session, event: dict) -> Tuple[int, dict]:
    """Process one event, compiling its ruleset with the LLM when it has one.

    This is the entry point the server uses.  The rules are compiled *before*
    the sync pipeline runs, so the pipeline itself stays synchronous and
    testable, and the LLM's network call never blocks the event loop.
    """
    if event.get("type") in ("SESSION_START", "RULES_UPDATE"):
        await precompile_ruleset(session, event)
    return process_event(session, event)


# --------------------------------------------------------------------------
# Capacity
# --------------------------------------------------------------------------

def capacity_key(event: dict) -> Tuple[str, int]:
    ts = parse_ts(event["ts"])
    return (ts.strftime("%Y-%m-%d"), ts.hour)


# --------------------------------------------------------------------------
# Response helpers
# --------------------------------------------------------------------------

def _money_body(
    decision: str,
    reason_codes: List[str],
    matched_rules: List[str],
    actions: List[dict],
    balance_after: int,
    facts: Dict[str, Any],
    explanation: str,
) -> Dict[str, Any]:
    return {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": balance_after,
        "facts": facts,
        "explanation": explanation,
    }


def _simple_explanation(decision: str, reason: str) -> str:
    return "%s (%s); facts: none." % (decision, reason)


# --------------------------------------------------------------------------
# The analyst verdict
# --------------------------------------------------------------------------

def apply_verdict(session, event: dict) -> None:
    """Apply an ANALYST_VERDICT's money effect and payee flagging."""
    ref_seq = event["ref_seq"]
    verdict = event["verdict"]

    ledger = session.ledger
    if ledger is None:
        return

    # --- the payee flag (independent of any money effect) ---
    if verdict == "FRAUD":
        ref_event = session.by_seq.get(ref_seq)
        if ref_event is not None and ref_event.get("type") == "TRANSFER":
            cp = ref_event.get("counterparty")
            if isinstance(cp, dict):
                payee = cp.get("account_id")
                if isinstance(payee, str) and payee:
                    ledger.fraud_payees.add(payee)

    # --- the money effect ---
    hold = ledger.holds.get(ref_seq)
    if hold is None or not hold.open:
        return
    if session.decisions.get(ref_seq) != "HOLD":
        return

    if verdict == "FRAUD":
        acc = ledger.accounts.get(hold.account_id)
        if acc is not None:
            acc.balance += hold.amount
        hold.open = False
    elif verdict == "LEGIT":
        if hold.receiver:
            recv = ledger.accounts.get(hold.receiver)
            if recv is not None:
                recv.balance += hold.amount
        hold.open = False


# --------------------------------------------------------------------------
# The pipeline
# --------------------------------------------------------------------------

def process_event(session, event: dict) -> Tuple[int, dict]:
    """Process one valid, non-duplicate event.  Returns (status, body)."""
    etype = event["type"]
    seq = event["seq"]

    def remember() -> None:
        session.history.append(event)
        session.by_seq[seq] = event

    # -- non-money types with side effects --------------------------------
    if etype == "SESSION_START":
        apply_config(session, event["config"])
        rules_json = event["config"].get("rules")
        pending = getattr(session, "pending_compile", None)
        if pending is not None:
            # The rules were compiled ahead of time by the hybrid compiler.
            ok, compiled = pending
            session.pending_compile = None
            if ok:
                apply_precompiled(session, rules_json, compiled)
            else:
                # The rules do not compile: the night runs on default-only
                # evaluation.  The default comes from the ruleset, so it is
                # kept even though the rules are not.
                session.ruleset_json = rules_json if isinstance(rules_json, dict) else None
        else:
            ok = compile_and_set_ruleset(session, rules_json)
            if not ok:
                # The rules do not compile: the night runs on default-only
                # evaluation.  The default comes from the ruleset, so it is
                # kept even though the rules are not.
                session.ruleset_json = rules_json if isinstance(rules_json, dict) else None
        remember()
        if not ok:
            return 422, {"error": "COMPILATION_FAILED"}
        return 200, ack()

    if etype == "RULES_UPDATE":
        rules_json = event["rules"]
        pending = getattr(session, "pending_compile", None)
        if pending is not None:
            ok, compiled = pending
            session.pending_compile = None
            if ok:
                apply_precompiled(session, rules_json, compiled)
            else:
                # The previous ruleset stays in force.
                session.ruleset_json = (
                    rules_json if isinstance(rules_json, dict) else None
                )
        else:
            ok = compile_and_set_ruleset(session, rules_json)
        remember()
        if not ok:
            return 422, {"error": "COMPILATION_FAILED"}
        return 200, ack()

    if etype == "ANALYST_VERDICT":
        apply_verdict(session, event)
        remember()
        return 200, ack()

    if etype in ("SESSION_END", "LOGIN", "DEVICE_CHANGE", "SIM_SWAP",
                 "PASSWORD_RESET", "BENEFICIARY_ADD"):
        remember()
        return 200, ack()

    ledger = session.ledger
    account_id = event["account_id"]
    amount = event["amount"]

    # -- step 1: money coming in -------------------------------------------
    if etype in MONEY_IN:
        acc = ledger.accounts[account_id]
        acc.balance += amount
        body = _money_body(
            "APPROVE", ["NONE"], [], [], acc.balance, {},
            _simple_explanation("APPROVE", "NONE"),
        )
        session.decisions[seq] = "APPROVE"
        remember()
        return 200, body

    # -- money out ----------------------------------------------------------
    acc = ledger.accounts[account_id]

    # step 2: frozen account
    if account_id in ledger.frozen:
        body = _money_body(
            "DECLINE", ["ACCOUNT_FROZEN"], [], [], acc.balance, {},
            _simple_explanation("DECLINE", "ACCOUNT_FROZEN"),
        )
        session.decisions[seq] = "DECLINE"
        remember()
        return 200, body

    # step 3: funds
    if acc.balance < amount:
        body = _money_body(
            "DECLINE", ["INSUFFICIENT_FUNDS"], [], [], acc.balance, {},
            _simple_explanation("DECLINE", "INSUFFICIENT_FUNDS"),
        )
        session.decisions[seq] = "DECLINE"
        remember()
        return 200, body

    # step 4: the rule engine
    ruleset = session.ruleset
    ctx = FeatureCtx(
        current=event,
        history=session.history,
        ledger=ledger,
        now=parse_ts(event["ts"]),
    )
    if ruleset is None:
        default = (session.ruleset_json or {}).get("default") or {}
        decision = default.get("decision", "APPROVE")
        reasons = [default.get("reason", "NONE")]
        matched_ids: List[str] = []
        facts: Dict[str, Any] = {}
        matched = []
    else:
        result = evaluate(ruleset, ctx)
        decision = result.decision
        reasons = list(result.reasons)
        matched_ids = list(result.matched_rules)
        matched = list(result.matched)
        facts = build_facts(ruleset, ctx)

    # step 5: hold capacity
    if decision == "HOLD":
        key = capacity_key(event)
        used = ledger.capacity_used.get(key, 0)
        if used >= ledger.hold_capacity_per_hour:
            decision = "APPROVE"
            reasons = ["HOLD_CAPACITY_EXCEEDED"]
        else:
            ledger.capacity_used[key] = used + 1

    # step 6: freeze
    actions: List[dict] = []
    if decision == "DECLINE" and any(
        r.decision == "DECLINE" and r.freeze for r in matched
    ):
        actions = [{"type": "FREEZE", "account_id": account_id}]
        ledger.frozen.add(account_id)

    # step 7: apply
    if decision == "APPROVE":
        acc.balance -= amount
        if event.get("rail") == "INTERNAL":
            receiver = ledger.accounts.get(event["counterparty"]["account_id"])
            if receiver is not None:
                receiver.balance += amount
    elif decision == "HOLD":
        acc.balance -= amount
        receiver_id = None
        if event.get("rail") == "INTERNAL":
            receiver_id = event["counterparty"]["account_id"]
        ledger.holds[seq] = Hold(seq, account_id, amount, receiver_id, True)

    body = _money_body(
        decision, reasons, matched_ids, actions, acc.balance, facts,
        make_explanation(decision, EvalResult(decision, reasons, matched_ids, matched), facts),
    )
    session.decisions[seq] = decision
    remember()
    return 200, body
