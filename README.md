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
  service compiles that text into an executable condition tree. The **Gemini
  model compiles it first**; the **hand-written parser is the deterministic
  fallback**, so a rule that neither backend can compile is the only failure
  and it fails just its own event.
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

## The configuration

Everything is read from the environment; nothing is read from a file.

| Name | Default | Meaning |
|---|---|---|
| `GEMINI_API_KEY` | *(empty)* | The Gemini key. **Set it on the host, never in the repo.** With no key the LLM stage is skipped and the parser compiles every rule. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | The model id. |
| `RULE_COMPILER` | `hybrid` | `hybrid` — the model first, the parser as the fallback. `parser` — the parser only (the emergency switch: the service behaves exactly as it did before the LLM compiler existed). `llm` — the model only, no fallback. |
| `GEMINI_TIMEOUT_S` | `4.0` | One model call. |
| `GEMINI_RULESET_TIMEOUT_S` | `6.0` | The whole ruleset. Below the request timeout, so a slow model is a 422 and never a hung request. |
| `GEMINI_MAX_ATTEMPTS` | `2` | The attempts per rule: the first one and the repair retry. |
| `GEMINI_MAX_CONCURRENCY` | `8` | How many rules of one ruleset are compiled at once. |

To run it with the model:

```bash
export GEMINI_API_KEY=...            # never commit this
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

To run it with the parser only:

```bash
RULE_COMPILER=parser uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 1
```

## The tests

```bash
python -m pytest tests/ -q
```

| File | What it covers |
|---|---|
| `tests/test_night0.py` | The Night 0 replay, exactly as the file describes it. Also runs against a deployed URL when `NIGHT_WATCH_BASE_URL` is set. |
| `tests/test_compiler.py` | The English parser: the Night 0 rule texts against the **official** compiled JSON, plus a corpus of phrasings covering every operator, boundary word, grouping form, list form, type-named value and empty list. |
| `tests/test_hybrid_compiler.py` | The hybrid compiler: the model is tried first, the parser is the fallback, the two never disagree by accident, the timeouts bound the work, and the cache and the in-flight dedup work. The model client is injected, so the file runs offline. |
| `tests/test_hybrid_service.py` | The hybrid compiler end to end through HTTP: the night replays identically with no key, identically with the model, and a ruleset that neither backend can compile is still a 422 with the previous rules in force. |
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
app/llm.py        # the Gemini backend and the prompt it is given
app/parser.py     # the English -> compiled-rule parser (the fallback)
app/tables.py     # the keyword tables and the feature specs
app/keywords.json # the single source of truth for what a fact means
```

The pure logic (validate, engine, features, rules, compiler) has no I/O, so
it is unit-testable directly. `app/llm.py` is the one module that talks to
the network, and its client is injected, so the tests never touch it either.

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
* **The rule compiler is hybrid.** The Gemini model compiles a rule first and
  the hand-written parser is the deterministic fallback: the model answers,
  and if it answers nothing usable twice, the parser answers. The result is
  accepted only when it passes the same strict validation either way, and a
  rule that neither backend can compile is a 422 for its own event only.
* **With no API key the service is unchanged.** The LLM stage is skipped and
  the parser compiles every rule, exactly as before the model existed. The
  Night 0 replay in `tests/test_hybrid_service.py` guards that, and
  `RULE_COMPILER=parser` reproduces it on demand.
* The API key is only ever read from `GEMINI_API_KEY`. It is never written to
  a tracked file and never logged.
* A rule that does not compile fails only its own event: a failed
  `RULES_UPDATE` leaves the running rules in force, and a failed
  `SESSION_START` leaves the night on default-only evaluation.
