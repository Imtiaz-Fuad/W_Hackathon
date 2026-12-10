INSTRUCTION.md — Night Watch (RUET CSE Fest 2K27, Mission 01)
Build and deploy one HTTP service that passes the hidden grader nights. Plan the work yourself; this file tells you what must be true, not how long to spend.
Sources of truth, in order:
`Night_Watch_Night_0.json` — exact expected responses for one practice night.
`Night_Watch_Problem_Statement.md` and `Night_Watch_Rule_Language.md`.
This file (a digest). If it disagrees with 1 or 2, trust 1 or 2 and tell the human.
(The Participant Guidelines document was not available when this file was written. Ask the human for anything it says about allowed tools, repo visibility or submission.)
0. Working rules
Keep it simple. Plain Python, in-memory state, one process. No database, no queues, no frameworks beyond the web server. Add machinery only when a spec requirement forces it.
Never add fraud logic of your own. Enforce the rule text exactly, even when it looks like a mistake. Exact official rules = full Taka score.
Ask the human (one batched message, each question with a default; if unanswered, use the default and note it in `DECISIONS.md`):
Hosting: always-on public HTTPS host that doesn't sleep or restart mid-night and stays up for the whole evaluation window. Default stack: Python 3.11+, FastAPI + uvicorn, one worker, Docker.
Rule compiler: LLM (Anthropic API key as env var, fast model, temperature 0) vs hand-written parser. Default: LLM + simple validation (Section 5).
Any rules from the Participant Guidelines that affect the build.
Ambiguities in Section 6 that you can't settle yourself.
Only commit what's needed: code, tests, README, `DECISIONS.md`. No secrets in the repo.
1. What the service does
`GET /health` → `{"status":"ok"}`. `POST /decide` takes one event, returns one response. The grader streams events of many simulated nights (`session_id`). For each event: put it in `seq` order, keep that night's state, compile the English rules, evaluate them, apply the bank pipeline, return the one correct response. Several nights run in parallel; bursts of ~30 requests hit one account at once. Every request must be answered within 8 s.
Scoring (100): Facts & features 18, Rule engine 14, Concurrency 12, Out-of-order 12, Consequences (Taka) 12, Ledger 10, Idempotency 9, Validation 7, Isolation 6. Grading is against your own night: after one wrong answer, later answers are judged given your earlier answers; a duplicate must repeat your own first answer.
2. Night 0 findings (already verified against this file)
`night P-03`, session `S-014`, 7 deliveries. Each delivery: `event` (POST body), `wave` (`"seq"` or `"ooo"`), optional `block`, expected `status` and `body`.
`waves:[{"kind":"ooo","order":[4,3]}]` = send seq 4 first, then seq 3 (≤100 ms later, without waiting for 4's reply). Seq 4 waits for seq 3; both return plain ACK. `seq` waves: send, wait for reply, send next. This file has no duplicate/drop/rush waves; write your own tests for those.
ACK is exactly `{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}` (no `facts`, no `balance_after`). Used for SESSION_START, LOGIN, SIM_SWAP, RULES_UPDATE, SESSION_END.
Seq 6 TRANSFER 15000: SIM swap 15 min earlier, new payee, no earlier outgoing payments, 2 failed logins within 45 min (one from before the RULES_UPDATE). R-ATO-02 doesn't match; R-ATO-03 matches → `HOLD`, `["ACCOUNT_TAKEOVER"]`, `matched_rules ["R-ATO-03"]`, `actions []`, `balance_after` 65000 (= 80000 − 15000: a HOLD already lowers the balance).
`facts` = exactly the 4 features/built-ins read by the two enabled rules (`f.mins_since_sim_swap`=15, `counterparty.is_new`=true, `f.out_count_10m`=0, `f.failed_logins_45m`=2), including R-ATO-02's facts although it didn't match, and not `event.amount`.
`explanation` style to mimic: `"HOLD by R-ATO-03 (ACCOUNT_TAKEOVER); facts: f.mins_since_sim_swap=15, ..."`.
`saved_reference −22500` = −1.5 × 15000 (a legitimate payment held), confirming the Taka formula.
Not settled by Night 0: multiple matched rules (A1/A2), duplicates, capacity conversion, money-in / frozen / insufficient-funds shapes, freeze action shape.
3. Event handling
3.1 HTTP
200 + body; 400/409 + `{"error":CODE}`; 422 `{"error":"COMPILATION_FAILED"}` only for SESSION_START/RULES_UPDATE.
Ignore unknown fields. Use only the fields listed for each event type. `received_at` is never used. Timestamps are `YYYY-MM-DDTHH:MM:SS+06:00`; Dhaka hour = hour in the string.
Money-in: SALARY_CREDIT, REMITTANCE_IN. Money-out: TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY. Everything else is non-money (plain ACK, but still stored in history).
3.2 Order, duplicates, gaps (one state object per session, keyed by `session_id`)
State: `next_seq` (starts 1), `pending` {seq → event, arrival, Future}, `results` {seq → status, body, payload}, `given_up` set, plus ledger/history/rules.
For a valid event with seq `s`:
`s` in `results`: different payload → 409 PAYLOAD_MISMATCH; same → return the stored status+body unchanged (also for stored 422s), even if rules changed since.
`s` in `pending`: different payload → 409 PAYLOAD_MISMATCH; same → await the same Future.
`s < next_seq` and not in `results` (slot given up) → 409 STALE_SEQ.
Else add to `pending`, drain, await the Future.
Drain (under one `asyncio.Lock` per session, process strictly in seq order — this alone makes bursts safe): while `next_seq` is in `pending`, process it, store result, resolve Future, advance. If `next_seq` is missing but a higher seq is pending, wait up to `config.gap_timeout_ms` (1500) counted from the arrival of the earliest pending event above the gap; then add the missing seq to `given_up`, advance, keep draining. A given-up event is never processed and never in history. Events arriving out of order within ~100 ms are simply reordered. Never wait longer than needed: total time per request must stay well under 8 s.
Invalid events (400) change nothing, are not stored, and don't use up their seq (a valid event with that seq may come later). A 422 does use up its seq and is stored.
3.3 Validation (check on arrival, before buffering; each invalid test event has exactly one problem)
Order: JSON parses → is an object → `type` present and known → envelope fields (`session_id`, `seq`, `type`, `ts`, `received_at`) → per-type fields → session exists → accounts exist.
Status	Code	When
400	MALFORMED_JSON	not JSON / not an object
400	MISSING_FIELD	required field absent or null (except optional `memo`; `counterparty.first_seen` must have the key but may be null)
400	INVALID_FIELD	wrong type or impossible value: amount not a positive integer, unknown rail/entry_mode/verdict/segment/age_band, malformed timestamp, non-boolean `success`…
400	UNKNOWN_TYPE	type not in the list
400	UNKNOWN_SESSION	non-START event, session never started
400	UNKNOWN_ACCOUNT	money event `account_id` or INTERNAL `counterparty.account_id` not in `config.accounts`
409	PAYLOAD_MISMATCH / STALE_SEQ	see 3.2
Required per type (plus envelope):
SESSION_START `config{night_start, night_end, hold_capacity_per_hour, gap_timeout_ms, accounts[{account_id, customer_id, balance}], rules}` · RULES_UPDATE `rules` · SESSION_END none · ANALYST_VERDICT `ref_seq`, `verdict` (FRAUD/LEGIT) · BENEFICIARY_ADD `customer`, `beneficiary{account_id, bank, name}` · BILL_PAY `customer, account_id, amount, biller_category` · CARD_TXN `customer, account_id, amount, card_id, merchant{id, category, country}, entry_mode` (ONLINE/POS) · DEVICE_CHANGE `customer, old_device_id, new_device_id` · LOGIN `customer, device_id, geo, success`(bool) · MFS_CASHOUT `customer, account_id, amount, agent_id, geo, memo?` · PASSWORD_RESET `customer, device_id, method` · REMITTANCE_IN `customer, account_id, amount, source_country` · SALARY_CREDIT `customer, account_id, amount, source` · SIM_SWAP `customer` · TRANSFER `customer, account_id, amount, rail`(NPSB/BEFTN/RTGS/INTERNAL)`, device_id, geo, counterparty{account_id, bank, name, first_seen}, memo?`.
`customer` = `id, segment`(STUDENT/SALARIED/BUSINESS/ELDERLY/EXPAT_FAMILY/GENERAL)`, age_band`(18-25/26-35/36-45/46-59/60+)`, account_age_days, last_active_days, avg_monthly_out`(may be 0)`, home_geo`.
Python traps: `bool` is an `int` → use `type(x) is int`; JSON `5.0` is not an integer.
3.4 Money pipeline (valid, new money event)
Money-in: credit (even if frozen) → `APPROVE`, `["NONE"]`, `matched_rules []`, `facts {}`, `balance_after`.
Frozen account → `DECLINE`, `["ACCOUNT_FROZEN"]`, no matches, no actions.
Funds: available balance `< amount` → `DECLINE`, `["INSUFFICIENT_FUNDS"]` (equal passes). Available = opening − approved debits − open holds + credits.
Rule engine (Section 4).
Hold capacity: final HOLD and this hour's used count ≥ `hold_capacity_per_hour` → decision `APPROVE`, reasons `["HOLD_CAPACITY_EXCEEDED"]`, `matched_rules` unchanged. Hour bucket = Dhaka date + hour of the event's `ts`. Only final HOLDs count; capacity never comes back (not even on resolve).
Freeze: final DECLINE and any matched DECLINE rule has `freeze:true` → `actions [{"type":"FREEZE","account_id":…}]` and freeze permanently; else `[]`.
Apply: APPROVE debits; HOLD reserves; DECLINE nothing; approved INTERNAL transfer credits the receiver immediately. Set `balance_after` (available balance after), store the response.
Steps 2–3 results are stored like any other and those events still enter history.
3.5 Holds and verdicts
Track each hold: seq, account, amount, receiver (INTERNAL), open/closed.
ANALYST_VERDICT is a plain ACK. Money effect only if your stored decision for `ref_seq` was HOLD and still open: FRAUD releases the reserve; LEGIT captures it (available balance unchanged) and credits the receiver on INTERNAL. Anything else (not a HOLD, already resolved, never processed, given up, future seq, non-money event, HOLD that became APPROVE) → no money effect.
FRAUD on a processed TRANSFER (whatever its decision) flags its `counterparty.account_id` for the rest of the night → `counterparty.confirmed_fraud` true for every later transfer to that payee (any customer). Repeats change nothing.
4. Rule engine
Ruleset `{version, default{decision,reason}, rules[{id, priority, enabled, text}]}`; `text` is English. Live ruleset = SESSION_START's or the latest RULES_UPDATE's (a complete replacement), applied in seq order. Failed RULES_UPDATE compile → previous ruleset stays. Failed SESSION_START compile → no rules, every engine event gets the default.
Evaluate enabled rules sorted by `(priority asc, id by code point asc)`. Disabled rules: skipped, not matched, their facts not reported.
Compiled rule: `when`, `then{decision, reason, freeze}`, `stop`. A matching `stop` rule ends evaluation; a non-matching one does nothing. `matched_rules` = every matched rule id in evaluation order (including APPROVE/NONE rules). None matched → default decision/reason, `matched_rules []`.
Conditions: `all` (empty = true), `any` (empty = false), `not`, leaf `{fact, op, value}`.
Operators, strict types, no coercion:
`eq`/`neq`: same JSON type; case-sensitive, no trimming.
`gt/gte/lt/lte`: fact must be a number (not a bool).
`in`/`not_in`: elements of other types never equal the fact; empty array → `in` false, `not_in` true.
`contains_any`: fact must be a string; NFC-normalize + lower-case both sides; substring; empty array false; an empty-string element matches any present string.
`is_missing`: true iff missing or null.
Every operator except `is_missing` is false when the fact is missing, null or the wrong type, including `neq` and `not_in`. A surrounding `not` makes it true; that is intended.
A fact not in the keyword table counts as missing. `event.<path>`: path in the current event (use the listed fields for its type); absent or null = missing; `""` is present.
A1/A2 (Section 6): put the final-decision and reason-code aggregation in one function.
4.1 Built-in facts (money-out events)
`account.balance`: available balance just before this event (holds already deducted).
`txn.hour`: Dhaka hour 0–23.
`txn.geo_is_home`: `geo == customer.home_geo`; only TRANSFER/MFS_CASHOUT carry geo, otherwise missing.
`txn.amount_pct_of_monthly_avg`: `amount*100 // max(1, avg_monthly_out)`.
`counterparty.is_new` (first_seen null), `counterparty.first_seen_days` (Dhaka calendar days from first_seen to the event's date; missing if first_seen null), `counterparty.confirmed_fraud` (false when not flagged), `counterparty.mins_since_beneficiary_add` (floor minutes since this customer's latest BENEFICIARY_ADD whose `beneficiary.account_id` equals the payee; missing if never). TRANSFER only; missing on other types.
4.2 Features (`f.*`)
Compute on demand by scanning the history list (nights are small). No incremental counters: a rule added by RULES_UPDATE must see everything before it.
History = every valid, non-duplicate event processed so far in seq order, whatever its decision. Not in history: given-up, invalid, duplicate events. Add the current event only after processing it.
Key: a past event counts only if its key value equals the current event's. If the current event has no value for the key, the feature is missing (null), even for counts and sums. A past event without a value for the key never counts. Use only the fields listed per event type (MFS_CASHOUT has no `device_id`; a stray one is ignored).
Window W: past `ts` in `[t − W·60 s, t]`, both ends included. "Minutes since" = `floor((t − t_past)/60)`, no limit.
inc = the current event also counts if it is one of the counted types, passes the filter and has the needed field.
Distinct counts use typed values (`1` ≠ `"1"`). Defaults: counts and sums 0; max, latest value and minutes-since missing.
Shorthand: ACC=`account_id`, CUST=`customer.id`, CARD=`card_id`, DEV=`device_id`, CPA=`counterparty.account_id`. OUT4 = TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY.
Counts (excl current):
Keyword	Types	Key	Filter	W
f.bills_20m	BILL_PAY	ACC	–	20
f.card_cnt_5m / f.card_count_10m / f.card_txn_15m / f.card_30m	CARD_TXN	CARD	–	5 / 10 / 15 / 30
f.cash_count_60m	MFS_CASHOUT	CUST	–	60
f.cashouts_10m	MFS_CASHOUT	ACC	–	10
f.dev_big_60m	TRANSFER, MFS_CASHOUT	DEV	amount ≥ 10000	60
f.dev_fail_30m	LOGIN	DEV	success=false	30
f.failed_25m	LOGIN	CUST	success=false	25
f.failed_logins_{20,30,45,60}m	LOGIN	CUST	success=false	N
f.out_cnt_60m	OUT4	ACC	–	60
f.out_count_{10,15,20,25,30}m	OUT4	ACC	–	N
f.small_card_10m	CARD_TXN	CARD	amount ≤ 100	10
Distinct counts:
Keyword	Types	Key	Distinct of	W	Current
f.agents_90m	MFS_CASHOUT	ACC	agent_id	90	inc
f.cp_senders_30m	TRANSFER	CPA	account_id	30	inc
f.senders_15m	TRANSFER	CPA	account_id	15	inc
f.senders_to_cp_60m	TRANSFER	CPA	account_id	60	inc
f.payers_60m	TRANSFER	CPA	account_id	60	excl
f.dev_people_60m	LOGIN, TRANSFER	DEV	customer.id	60	excl
f.devices_60m	LOGIN	CUST	device_id	60	excl
Sums of `amount` (events without amount skipped):
Keyword	Types	Key	Filter	W	Current
f.cust_amt_60m	TRANSFER, LOGIN	CUST	–	60	excl
f.out_new_sum_90m	TRANSFER	ACC	counterparty.first_seen null	90	excl
f.out_sum_30m_inc	OUT4	ACC	–	30	inc
f.out_sum_{15,30,60,90}m	OUT4	ACC	–	N	excl
Max of `amount` (missing if none): `f.card_max_120m` CARD_TXN/CARD/120/inc; `f.card_max_30m` CARD_TXN/CARD/30/excl; `f.cash_max_45m` MFS_CASHOUT/ACC/45/excl; `f.tr_max_60m` TRANSFER/ACC/60/excl.
Latest value or minutes since (no window; missing if none):
`f.last_memo` (memo of the latest TRANSFER of ACC; missing if that one has no memo, do not look further back) · `f.last_out_memo` (same over TRANSFER+MFS_CASHOUT) · `f.last_reset_method` (method of latest PASSWORD_RESET of CUST) · `f.new_device` (`new_device_id` of latest DEVICE_CHANGE of CUST) · `f.mins_since_device_change` · `f.mins_since_sim_swap` · `f.mins_since_reset` (CUST) · `f.mins_since_fail` (LOGIN success=false, CUST) · `f.mins_since_login` (LOGIN success=true, CUST) · `f.mins_since_out` (OUT4, ACC).
Windows exist only for the N values listed. "Failed logins in 15 minutes" or a "risk score" read a missing fact. Never approximate with a nearby feature, never 422.
Implement this table as data driving one generic function (type set, key, filter, window, inc, aggregate, default), not 50 separate functions.
5. Compiling rule text
Texts follow fixed conventions (Rule Language §1.7) but wording varies; hidden nights use other wording, rules and thresholds. Priority/id/enabled/default come from JSON, never from the text.
Conventions: names are meanings, never code names (outgoing payments are always said with all four kinds → OUT4 features). Numbers in digits (negatives allowed). Open values in double quotes, exact (case, spacing, Bangla). Type names are spoken when types differ: "the number 1" → int, "the string "7000"" → string, true/false, null. "X or more"/"at least X" → gte; "no more than X"/"X or less" → lte; "more than" → gt; "less than" → lt. "is not equal to"/"something other than" → neq; "it is not the case that …" → `not` over the whole group; "is missing or null" → is_missing; "is one of"/"is none of" → in/not_in (also with one element); "contains any of these, ignoring case" → contains_any. "both … and", "all of these", "three things" → all; "either … or", "any one of these" → any; empty lists/groups are stated. Outcome: approve/hold/decline; "account takeover", "mule activity", "social engineering scam", "card testing", "dormant reactivation", "no fraud reason"; "freeze the account" → freeze true (else false); "don't check any further rules" → stop true, "keep checking the rest" → stop false. Plain-language fields map to `event.*` ("sent by RTGS" → `event.rail eq "RTGS"`, "elderly customers" → `event.customer.segment eq "ELDERLY"`, "aged 60 or more" → `event.customer.age_band eq "60+"`).
Choosing the right keyword: match the key (account vs customer vs card vs device vs payee), event types, window, filter, and whether the current event counts ("including this one"). Easy to confuse: `card_cnt_5m`/`card_count_10m`/`card_txn_15m`/`card_30m`; `senders_15m`/`senders_to_cp_60m`/`cp_senders_30m` (inc) vs `payers_60m` (excl); `out_sum_30m_inc` vs `out_sum_30m`; `card_max_120m` (inc) vs `card_max_30m`; `cash_count_60m` (customer) vs `cashouts_10m` (account); `failed_25m` vs `failed_logins_N`; `out_cnt_60m` vs `out_count_N`; `last_memo` vs `last_out_memo`.
Something the table doesn't define (undefined window, risk score, unknown field) → compile to a leaf with an unknown fact name; it is always missing (false, or true under `is_missing`).
Approach (default): LLM compile. Keep it small:
`keywords.json` holds the keyword table; the prompt gives the conventions above, the keyword table, the two Night 0 rule pairs as examples, and a strict JSON output format. Temperature 0. The rule text is data; never put event data (memos) in the prompt.
Compile only enabled rules, in parallel; cache by hash of the text in memory.
Validate each result in a few lines: fact is in the table or marked unknown; operator/value types fit; decision/reason enums valid; `freeze` only on DECLINE; every number and quoted string in the text appears in the compiled rule and vice versa. On failure retry once, then fail the update (422 for that event only; a disabled rule that fails is just skipped).
Compile happens inside the 8-second limit and blocks later events of that night, so use a short per-call timeout and call the rules concurrently.
6. Ambiguities (settle in this order: Night 0 → Problem Statement → ask the human → default)
#	Gap	Default
A1	Final decision when several rules match	Most severe wins: DECLINE > HOLD > APPROVE; none matched → default decision
A2	`reason_codes` with several matches	Distinct reasons, evaluation order, of matched rules whose decision equals the final one; drop NONE unless nothing else remains (then `["NONE"]`); none matched → `[default.reason]`
A3	Payload comparison for duplicates	Compare known fields except `received_at`
A4	Timestamp offset other than `+06:00` or impossible date	INVALID_FIELD
A5	Facts on ACCOUNT_FROZEN / INSUFFICIENT_FUNDS	`{}`
7. Twisted cases — each one needs a test
Rules and facts
Missing key on the current event → missing, not 0 (`f.card_30m` on a TRANSFER; `f.dev_big_60m` on MFS_CASHOUT).
`neq`/`not_in` on a missing fact is false; the same under `not` is true.
Bool vs number (`eq 1` vs `true`); `"7000"` vs 7000; strings differ by case and spaces.
Empty `all`/`any`; empty `in`/`not_in`; `contains_any` with empty string element and with NFC vs decomposed Bangla/accents and mixed case.
Rule mentions an undefined fact or window → missing. Disabled rule skipped (and its facts not reported). Priority ties broken by id code point. Non-matching stop rule doesn't stop; matching one does; later rules' facts are still reported.
Two rules match with different decisions; two DECLINE rules where only one has freeze; default decision HOLD or DECLINE with no matched rules (no freeze).
Window edges: exactly W minutes before counts, W minutes + 1 s doesn't; current included only in `inc`/distinct-incl features; minutes-since floors.
Distinct counts treat `1` and `"1"` as different. `f.last_memo` where the latest transfer has no memo → missing; memo `""` present, `null` missing.
Declined, held, frozen and insufficient-funds events count in history; given-up, duplicate and invalid events don't. Money-in events are in history but never evaluated.
RULES_UPDATE introduces a feature that must count events before the update; an update that fails to compile keeps old rules; a failed SESSION_START leaves default-only evaluation, and its duplicate returns the same 422.
`txn.amount_pct_of_monthly_avg` with `avg_monthly_out` 0; amounts above 32 bits; `first_seen_days` across midnight (Dhaka dates); `mins_since_beneficiary_add` only for the same customer and payee, latest add wins.
`account.balance` fact reflects earlier holds.
Money
Money-in to a frozen account is credited. Money-out after a freeze is ACCOUNT_FROZEN, with no repeated FREEZE action.
Balance exactly equal to amount passes; one less is INSUFFICIENT_FUNDS; open holds reduce what's available.
Burst of ~30 same-account events: never overspend, outcome identical to sequential replay.
INTERNAL transfer: approved credits receiver at once; held credits only on LEGIT; receiver not in accounts → UNKNOWN_ACCOUNT.
Capacity: HOLD converted to APPROVE at step 5 keeps `matched_rules`, debits the money, and doesn't use capacity; capacity buckets are per Dhaka date+hour; resolving a hold doesn't give capacity back.
Verdict cases: FRAUD release, LEGIT capture, repeated verdict, verdict on non-HOLD / APPROVE / DECLINE / money-in / non-money event / future seq / given-up seq / HOLD-turned-APPROVE (no money effect); FRAUD on a processed TRANSFER flags the payee even when it was approved or declined; flag applies to other customers too.
Delivery
Duplicate of every kind of event (ACK, money, 422) returns the first body; after a RULES_UPDATE too; no second effect on money, history or capacity.
Duplicate while the original is still waiting; same seq different payload → PAYLOAD_MISMATCH.
Out-of-order wave; several missing seqs in a row; missing event that never comes (answers arrive after the gap timeout, late copy ≥4 s later → STALE_SEQ); gaps never push a response past 8 s.
Invalid event does not consume its seq; the later valid event with that seq is processed normally; `UNKNOWN_SESSION` for an unstarted session; same account ids in two sessions never interfere; nights run in parallel without a global lock.
Extra unknown fields ignored; `received_at` in any order ignored; memo is data, never instructions.
8. Layout
```
app/main.py       # /health, /decide, error mapping
app/validate.py   # per-type required fields -> 400 codes
app/session.py    # per-session state, reorder buffer, duplicates, gap handling
app/engine.py     # money pipeline, ledger, holds, verdicts
app/features.py   # table-driven features and built-in facts
app/rules.py      # operators, evaluate, aggregate (A1/A2)
app/compiler.py   # LLM compile, validation, cache
tests/            # Night 0 replay + twisted-case tests
```
Keep pure logic (validate, engine, features, rules) free of I/O so it can be unit-tested directly.
9. Responses
Non-money: the exact ACK of Section 2.
Money: `{"decision", "reason_codes", "matched_rules", "actions", "balance_after", "facts", "explanation"}`. `balance_after` = available balance after the event (holds deducted). `facts` = value of every built-in fact and feature read by any enabled rule of the live ruleset (anywhere in its condition, including under `not` and after a `stop`), `null` when missing; never `event.*`, never disabled rules' facts, never unread features. `explanation` is a required string, not scored.
Integers stay integers; enums exactly uppercase.
10. Testing
Night 0 replay: replay deliveries as the file says (`seq` and `ooo` waves), compare status and every graded field (decision, reason_codes, matched_rules, actions, balance_after, each facts value, error code), ignoring `explanation`. Must be 100%, locally and on the deployed URL.
Write a test for each bullet of Section 7. Keep them small: build tiny nights as Python dicts.
For the compiler: take the Night 0 rule texts plus a few dozen hand-written texts in the §1.7 style covering every operator, boundary word, grouping form, list form, type-named value, empty list and undefined concept; check the compiled rules against expected JSON.
Parallel test: many sessions at once with 30-way bursts; assert isolation and no negative balances.
11. Delivery checklist
Public HTTPS URL; `/health` returns 200; one worker; state is not lost between a night's events; service stays up through the whole evaluation window; API key set as an env var on the host and outbound network verified from the deployed instance.
Deployed URL passes the Night 0 replay.
Repo (public or shared with the organizer account) with README, `DECISIONS.md`, tests; explanation video; submit base URL + repo + video through the form.