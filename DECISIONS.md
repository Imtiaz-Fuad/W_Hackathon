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

### The rule compiler is hand-written, not an LLM

The digest offers "LLM compile" or "hand-written parser" and defaults to the
LLM. The hand-written parser was chosen because:

* **No latency.** The compile happens inside the 8-second per-request budget
  and blocks the later events of the night. A deterministic parser takes
  microseconds.
* **No failure mode.** No API key to expire, no rate limit, no network. The
  service cannot be taken down by an upstream provider.
* **No secrets.** The repository has no key and the deployed instance needs
  no outbound network.
* **Reproducibility.** The same rule text always compiles to the same rule.

The parser resolves a subject phrase by its **structural signature** — the
event types, the key, the window, the filter and whether the current event
counts — against the one table in `app/keywords.json`. A phrase that matches
no signature degrades to an unknown fact name, which is always missing, so a
hidden night's unfamiliar wording costs that one rule rather than the night.

The two Night 0 rule texts are asserted against the **official** compiled
JSON in `tests/test_compiler.py`.

### The compiled rule is validated against its own text

Every number and every quoted string in a rule's text must appear in the
compiled rule, and vice versa. This catches a parser that mis-resolves a
feature or drops a threshold. A rule that fails the check is a compile
failure: it fails only its own event (422 for a `SESSION_START` or a
`RULES_UPDATE`), and the rules that were already running stay in force.

Bare words are not part of this check. The check exists to catch a quoted
literal that the parser mangled; a bare enum word ("the rail is RTGS") is not
a quoted literal and is not compared.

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

## The operating rules

* Never add fraud logic of your own. The rule text is the rule; enforce it
  exactly, even where it looks like a mistake.
* Only commit what is needed: the code, the tests, the README and this file.
  No secrets.
* Do not redeploy during the evaluation window: the state is in memory, so a
  restart loses the night.
