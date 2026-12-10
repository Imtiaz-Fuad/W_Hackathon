# Decisions

Every ambiguity in the source documents, how it was resolved, and why. The
resolution order was **Night 0 → Problem Statement → Rule Language → the
digest (`puku.md`) → a default**.

Where the official documents say nothing at all, the default comes from the
digest and is marked **[invented]** — it is a guess, not a rule. Those are
listed again under "Open questions" at the bottom.

## The ambiguities

| # | Ambiguity | Resolution |
|---|---|---|
| A1 | Final decision when several rules match | **Most severe wins**: `DECLINE > HOLD > APPROVE`. If nothing matched, the default decision. **[invented]** — the official docs never define it. |
| A2 | `reason_codes` when several rules match | The distinct reasons of the matched rules **whose decision equals the final decision**, in evaluation order. `NONE` is dropped unless nothing else remains (then `["NONE"]`). No match → `[default.reason]`. **[invented]** |
| A3 | Payload comparison for duplicates | Compare the known fields of the event type, **except `received_at`** and except unknown extra fields. An absent optional `memo` and a null `memo` are the same. |
| A4 | A timestamp offset other than `+06:00`, or an impossible date | `INVALID_FIELD` (400). Only `YYYY-MM-DDTHH:MM:SS+06:00` is accepted. |
| A5 | `facts` on `ACCOUNT_FROZEN` / `INSUFFICIENT_FUNDS` | `{}`. Those events never reach the rule engine. |
| A6 | `f.out_count_30m` vs `f.out_sum_30m_inc` vs `f.out_sum_30m` | Three distinct keywords. `f.out_sum_{15,30,60,90}m` excludes the current event; `f.out_sum_30m_inc` includes it. |
| A7 | `f.devices_60m` (the digest omits it) | It exists: distinct `device_id` over the earlier LOGINs of the same **customer**, window 60 m, excluding the current event. |
| A8 | `f.cp_senders_30m`'s key | Key = CPA (`counterparty.account_id`), distinct-of = `account_id` (the sender's account). Both documents agree. |
| A9 | `f.cust_amt_60m`'s types are TRANSFER and LOGIN | Both. LOGIN has no `amount`, so it contributes nothing — implemented literally rather than narrowed to TRANSFER. |
| A10 | `received_at` in the envelope | Required as an envelope field (absent or null → `MISSING_FIELD`), but never used for anything and never part of a payload comparison. |
| A11 | The order of the money pipeline | The Problem Statement's 7 steps. Steps 1–3 (money-in, frozen, funds) short-circuit; steps 5–7 (capacity, freeze, apply) always follow step 4. |
| A12 | `counterparty.is_new` (the digest says "first_seen null") | TRANSFER only. On any other event type it is **missing** (null), not `false`. The same for all five `counterparty.*` built-ins. |
| A13 | `txn.geo_is_home` | Missing unless the event carries a `geo`. Only TRANSFER and MFS_CASHOUT do (money-out **and** a geo). LOGIN has a geo but is not a money-out event, so it is missing there too. |
| A14 | `account.balance` | Money-out events only. Missing on money-in and non-money events. |
| A15 | `txn.hour`, `txn.amount_pct_of_monthly_avg` | Money-out events only. |
| A16 | `f.last_memo` vs `f.last_out_memo` | `last_memo` = the latest earlier TRANSFER of the account; `last_out_memo` = the latest earlier TRANSFER **or** MFS_CASHOUT. Both are missing if that latest event has no memo — they do **not** look further back. |
| A17 | "Latest" for the `last_*` and `mins_since_*` features | The **earlier** event. The current event is never included: it joins the history only after it has been processed. |
| A18 | `f.mins_since_*` and `f.last_*` windows | No time window at all. Only the type set, the key and any extra filter apply. |
| A19 | `f.mins_since_fail` / `f.mins_since_login` | `mins_since_fail` = the latest earlier LOGIN with `success == false`; `mins_since_login` = the latest earlier LOGIN with `success == true`. Key = CUST. |
| A20 | `f.dev_people_60m` | Excludes the current event. Distinct-of = `customer.id`. |
| A21 | `f.out_new_sum_90m`'s filter | `event.counterparty.first_seen` is missing or null. |
| A22 | `ANALYST_VERDICT`'s required fields | `ref_seq` (a positive integer) and `verdict` (`FRAUD` or `LEGIT`). |
| A23 | A late copy of a dropped event | `STALE_SEQ` (409). The gap timeout is 1500 ms, so a copy arriving later lands on a seq that is already in `given_up`. |
| A24 | Does a duplicate of a 422 return the 422? | Yes. A 422 uses up its seq and is stored, and a duplicate returns the stored status and body unchanged. |
| A25 | Does a duplicate of a 400 return the 400? | It is re-validated from scratch and produces the same 400. A 400 changes nothing, is not stored and does not use up its seq. |
| A26 | `f.card_max_120m` vs `f.card_max_30m` | `card_max_120m` includes the current event; `card_max_30m` excludes it. |
| A27 | `f.senders_15m` / `f.senders_to_cp_60m` / `f.cp_senders_30m` vs `f.payers_60m` | The first three include the current event; `f.payers_60m` excludes it. `senders_to_cp_60m` and `payers_60m` share a window but differ on inclusion. |
| A28 | An unknown fact name in a rule | Always **missing**. The name is still reported in `facts`, with the value `null` — the grader looks up the names it expects, and a missing key would look absent. **[invented]** — the Rule Language says "echo them as null or leave them out". |
| A29 | A feature value in `facts` when the feature is missing | `null`. Every fact the rules read has a key, even when the value is null. |
| A30 | `f.*` for money-in and non-money events | Those events never reach the rule engine, so their `facts` is `{}`. |

## The design decisions

### The rule compiler is hybrid: the LLM first, the parser as the fallback

The digest offers "LLM compile" or "hand-written parser" and defaults to the
LLM. The requirement was: **the LLM is the primary compiler, and the
hand-written parser is the deterministic fallback**. Both are kept.

The order for every **enabled** rule is:

> **LLM attempt 1 → LLM attempt 2 (the repair attempt) → the parser.**

A result is accepted only when it passes the **identical** strict validation
(`validate_compiled`) that the parser has always passed. **422
`COMPILATION_FAILED` only when all three fail.** A disabled rule is skipped
and never compiled at all.

**The LLM wins when the two disagree.** The parser resolves a subject phrase
by a heuristic relaxation ladder; the model is given the whole keyword table
and picks by hand. The parser is the fallback, not the tie-breaker.

Why the parser is kept at all: the model can be unreachable, rate-limited or
briefly unavailable ("high demand" — observed live, HTTP 503), and the parser
costs microseconds, so a failed model costs nothing but the night stays
compilable.

Why the model is primary: the parser only knows the wording it was written
for. A hidden night may phrase a rule in a way the parser has never seen, and
the parser's fallback there is an unknown fact name — which is always
missing, so the rule silently never matches. The model sees the whole table
and the conventions, so unfamiliar wording still compiles.

**With no API key the LLM stage is skipped entirely** and the service behaves
byte for byte as it did before the LLM compiler existed. The Night 0 replay
in `tests/test_hybrid_service.py` is the regression test for that, and
`RULE_COMPILER=parser` is the emergency switch that reproduces it on demand.

The API key is read from `GEMINI_API_KEY` only. It is never written to a
tracked file and never logged.

### The compiled rule is validated against its own text

Every number and every quoted string in a rule's text must appear in the
compiled rule, and vice versa. This catches a parser that mis-resolves a
feature or drops a threshold. A rule that fails the check is a compile
failure: it fails only its own event (422 for a `SESSION_START` or a
`RULES_UPDATE`), and the rules that were already running stay in force.

Bare words are not part of this check. The check exists to catch a quoted
literal that the parser mangled; a bare enum word ("the rail is RTGS") is not
a quoted literal and is not compared.

### The compile is bounded, and the parser is never starved of time

The grader allows 8 s per request and the service waits at most
`REQUEST_TIMEOUT_S = 7.0` s for an event. The compile happens inside that
budget and blocks the later events of the night, so it is bounded twice:

| Stage | Budget |
|---|---|
| one LLM call | `GEMINI_TIMEOUT_S`, default 4.0 s |
| the whole ruleset (all rules, concurrently) | `GEMINI_RULESET_TIMEOUT_S`, default 6.0 s |
| a retry, before it may start | 2.5 s of the ruleset budget must be left |

The ruleset budget is deliberately **below** `REQUEST_TIMEOUT_S`, so a slow
model yields a proper **422**, never a hung request and never a 500.

The important part is the **last** row. The parser is microseconds away, so
a ruleset whose budget is spent on the model must still reach it: when the
budget cannot hold a retry, the retry is skipped and the parser answers
immediately. A slow model therefore costs latency, never the night.

Measured live against the Gemini API (cold, no cache): a `SESSION_START` with
one rule takes 2.7 s and a `RULES_UPDATE` with two rules 2.6–4.0 s, against
the 8 s limit. A rule already compiled is cached by the hash of its text, so
the second night with the same rules pays nothing.

The rules of one ruleset are compiled **concurrently**, and the compile of one
text is **deduplicated in flight**, so N nights that share a rule text issue
one call.

### The rule text is data, never an instruction

A memo is a memo. It is stored, compared and reported as a value; it never
changes how a rule is compiled or how an event is decided. A quoted value in
a rule text is protected from the marker extraction, so a memo that happens
to contain "hold it for the analysts" cannot change a rule's outcome.

### One lock, one drain task, per session

Each session has an `asyncio.Lock` and at most one drain task. The drain
walks `next_seq` in order, so the money pipeline of a session can never
interleave and a burst of 30 requests against one account cannot overspend.
There is no global lock: nights run in parallel.

A request never waits longer than it must. When the next seq is missing, the
drain waits at most `gap_timeout_ms` (1500 ms by default), counted from the
arrival of the earliest pending event above the gap, then gives the slot up.

### The ledger keeps a single available balance

A hold reserves its amount by decrementing the balance, so "available
balance" is one number: opening balance − approved debits − open holds +
credits. `balance_after` is that number after the event. A `FRAUD` verdict
adds the reserve back; a `LEGIT` verdict leaves it debited and credits the
receiver of an INTERNAL transfer.

### The engine owns the per-seq decisions

The verdict logic needs "the stored decision for `ref_seq` was HOLD". The
engine keeps that in `session.decisions`, rather than reaching into the
transport layer's result store. The engine stays a pure function of the
session state, so it can be unit-tested without the HTTP machinery.

### The capacity counter never comes back

`ledger.capacity_used` is keyed by the Dhaka date and hour of the event's
`ts`. Only a final HOLD increments it, and a comparison is `used >= capacity`.
Resolving a hold does not return the capacity.

### The `facts` key order follows the rules

The keys are the facts read by the enabled rules, in evaluation order, and
within a rule in the order the condition tree names them. `event.*` is never
included. A disabled rule's facts are never included.

### The keyword table is loaded at import, and loudly

`app/tables.py` reads `app/keywords.json` at import time. A missing or
unreadable file raises at import rather than silently emptying the feature
table, the event types and the money pipeline.

## Open questions

These were not settled by the source documents. The defaults below are in
force; the human should confirm them.

| # | Question | Default in force |
|---|---|---|
| 1 | How do several matching rules combine? (A1, A2) | Most severe wins; the reasons of the rules that share the final decision. |
| 2 | Which host? | A paid Render `starter` instance, which never sleeps. A free tier would sleep after 15 minutes of inactivity and fail the evaluation window. |
| 3 | `seq < 1` | `INVALID_FIELD`. |
| 4 | `type` present but not a string | `UNKNOWN_TYPE`. |
| 5 | A failed `SESSION_START` | The config and the accounts still apply; the rules do not; the night runs on default-only evaluation and the event is a 422. |
| 6 | `config.accounts[].balance` may be negative | Accepted — any integer. |
| 7 | A second `SESSION_START` in the same session | The session is re-initialised. |
| 8 | Does a 422 event enter the history? | Yes — it is valid and it was processed. |
| 9 | Does the Participant Guidelines constrain the toolchain, the repo visibility or the submission? | Nothing is assumed; the document was not available. |
| 10 | Is an undefined concept in a rule really "missing" rather than a compile failure? | Missing. The Rule Language and the digest both say so, and the digest says "never 422". |
| 11 | Which Gemini model? | `gemini-3.5-flash-lite`. `gemini-2.5-flash` returns 404 for this key ("no longer available to new users") and `gemini-3.5-flash` returned an empty body. The model is configurable through `GEMINI_MODEL` for exactly this reason. |
| 12 | What happens when the grader's environment has no API key? | The LLM stage is skipped entirely and the parser compiles every rule, exactly as the service did before the LLM compiler existed. This is the behaviour the Night 0 replay test guards. |

## The environment variables

| Name | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | *(empty)* | The Gemini key. Empty ⇒ the LLM stage is off and the parser-only behaviour runs. **Never committed.** |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | The model id. |
| `RULE_COMPILER` | `hybrid` | `hybrid` (LLM first, parser as the fallback) \| `parser` (the parser only — the emergency switch) \| `llm` (the model only, no fallback). |
| `GEMINI_TIMEOUT_S` | `4.0` | One LLM call. |
| `GEMINI_RULESET_TIMEOUT_S` | `6.0` | The whole ruleset. Below `REQUEST_TIMEOUT_S` (7.0), so a slow model is a 422 and never a 500. |
| `GEMINI_MAX_ATTEMPTS` | `2` | The attempts per rule: the first one and the repair retry. |
| `GEMINI_MAX_CONCURRENCY` | `8` | How many rules of one ruleset are compiled at once. |

## The operating rules

* Never add fraud logic of your own. The rule text is the rule; enforce it
  exactly, even where it looks like a mistake.
* Only commit what is needed: the code, the tests, the README and this file.
  No secrets.
* Do not redeploy during the evaluation window: the state is in memory, so a
  restart loses the night.
