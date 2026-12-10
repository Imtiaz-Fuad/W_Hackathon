# Night Watch

A real-time fraud rule engine for simulated banking nights.

The grader streams events of many simulated nights into one HTTP service.
Each event carries a `session_id` and a `seq`; the service keeps one night's
state per session, compiles the night's English rules, evaluates them, runs
the money pipeline, and returns one response per event.

```
GET  /health   ->  {"status":"ok"}
POST /decide   ->  one response per event
```

## What it does

* **Compiles English rules.** A ruleset arrives as JSON; each rule's `text`
  is English ("If the account has sent 3 or more outgoing payments in the 10
  minutes before this one, hold it for the analysts as card testing"). The
  service compiles that text into an executable condition tree, deterministically
  and offline.
* **Computes facts.** 49 windowed features (`f.*`), 8 built-in facts and the
  `event.*` fields of the current event, all driven by one table-driven
  function in `app/features.py`.
* **Evaluates rules.** Strict-typed operators, `all`/`any`/`not` grouping,
  priority order, `stop`, and the A1/A2 decision and reason aggregation.
* **Runs the money pipeline.** Money-in, frozen accounts, insufficient funds,
  rule evaluation, hold capacity, freeze actions and the ledger.
* **Survives the delivery.** Out-of-order events are reordered, duplicates
  repeat the first answer, gaps time out, and a burst of 30 requests against
  one account never overspends.

## Running it

```bash
pip install -r requirements.txt
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

**One worker.** The night state lives in memory, so a second worker would
split a night across two processes. There is no database and no queue: the
state is a Python dict per session.

### With Docker

```bash
docker build -t night-watch .
docker run -p 8000:8000 night-watch
```

### On Render

`render.yaml` describes a Docker web service with `healthCheckPath: /health`.
It uses the **paid `starter` plan on purpose**: the free tier sleeps after 15
minutes of inactivity and dies when the monthly hours run out, and the
service must stay up for the whole evaluation window.

## The tests

```bash
python -m pytest tests/ -q
```

| File | What it covers |
|---|---|
| `tests/test_night0.py` | The Night 0 replay, exactly as the file describes it. Also runs against a deployed URL when `NIGHT_WATCH_BASE_URL` is set. |
| `tests/test_compiler.py` | The English parser: the Night 0 rule texts against the **official** compiled JSON, plus a corpus of phrasings covering every operator, boundary word, grouping form, list form, type-named value and empty list. |
| `tests/test_operators.py` | The strict-typed operators and the `all`/`any`/`not` evaluation. |
| `tests/test_features.py` | One test per row of the feature table. |
| `tests/test_twisted_rules.py` | Twisted cases, group 1: rules and facts. |
| `tests/test_twisted_money.py` | Twisted cases, group 2: the money pipeline, holds and verdicts. |
| `tests/test_twisted_delivery.py` | Twisted cases, group 3: duplicates, ordering, gaps, isolation. |
| `tests/test_validate.py` | The validation layer: the check order, the per-type fields, the error codes. |
| `tests/test_parallel.py` | Many sessions at once, 30-way bursts, no overspend, no cross-session leakage. |

To check a deployed instance, set the base URL and run the Night 0 replay:

```bash
NIGHT_WATCH_BASE_URL=https://night-watch.onrender.com python -m pytest tests/test_night0.py -q
```

## The layout

```
app/main.py       # /health, /decide, the HTTP status mapping
app/validate.py   # per-type required fields -> the 400 codes
app/session.py    # per-session state, the reorder buffer, duplicates, gaps
app/engine.py     # the money pipeline, the ledger, the holds and verdicts
app/features.py   # the table-driven features and the built-in facts
app/rules.py      # the operators, the evaluation, the A1/A2 aggregation
app/compiler.py   # the ruleset compilation, the validation, the cache
app/parser.py     # the English -> compiled-rule parser
app/tables.py     # the keyword tables and the feature specs
app/keywords.json # the single source of truth for what a fact means
```

The pure logic (validate, engine, features, rules, compiler) has no I/O, so
it is unit-testable directly.

## Responses

A non-money event returns exactly:

```json
{"decision":"ACK","reason_codes":["NONE"],"matched_rules":[],"actions":[]}
```

A money event returns:

```json
{"decision":"APPROVE","reason_codes":["NONE"],"matched_rules":[],"actions":[],
 "balance_after":99000,"facts":{},"explanation":"APPROVE (NONE); facts: none."}
```

`facts` holds the value of every built-in fact and feature read by any
enabled rule of the live ruleset, `null` when the fact is missing. It never
holds `event.*`, never a disabled rule's facts and never an unread feature.

Errors are `{"error":"CODE"}`: `MALFORMED_JSON`, `MISSING_FIELD`,
`INVALID_FIELD`, `UNKNOWN_TYPE`, `UNKNOWN_SESSION`, `UNKNOWN_ACCOUNT` (all
400), `PAYLOAD_MISMATCH` and `STALE_SEQ` (409), and `COMPILATION_FAILED`
(422, for `SESSION_START` and `RULES_UPDATE` only).

## Notes for the reader

* `DECISIONS.md` records every ambiguity and how it was resolved. The
  important ones are A1 (several rules match), A2 (reason codes) and A28
  (unknown fact names).
* The rule parser is hand-written and deterministic. It has no API key, no
  network access and no latency; a rule that it cannot understand degrades
  to "always missing" rather than failing the night.
* A rule that does not compile fails only its own event: a failed
  `RULES_UPDATE` leaves the running rules in force, and a failed
  `SESSION_START` leaves the night on default-only evaluation.
