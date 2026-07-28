# llm-cost-ledger

**"What does this cost per ticket?" is the question every LLM feature eventually gets asked, and most codebases can only answer it with a shrug and a monthly invoice.**

This is a small Postgres-backed ledger that records one row per model call — tokens, latency, purpose, tenant, and a trace ID — so that per-unit cost becomes a derivation instead of an estimate. You can point at a single request and show the four model calls it made and what each one cost.

It is under 500 lines. It is not an observability platform.

```python
from llm_cost_ledger import Ledger, RateTable

ledger = Ledger(connect, service_name="api", rates=RateTable.from_toml("rates.toml"))

with ledger.track("anthropic", "claude-haiku-4-5",
                  purpose="classify", trace_id=req_id, tenant_id=account) as ev:
    resp = client.messages.create(...)
    ev.prompt_tokens = resp.usage.input_tokens
    ev.completion_tokens = resp.usage.output_tokens
```

That's the whole integration. Latency is timed for you, failures are recorded with their exception type, and nothing in this library can raise into your request path.

---

## The two rules it exists to enforce

### 1. An unverified rate stores NULL, never 0

A zero cost is a claim that the call was free. A null cost is an admission that you don't know what it cost. Collapsing them makes your spend report wrong in the direction that looks best, which is the direction nobody audits.

So `estimated_cost_usd` is nullable, a database constraint keeps it null exactly when `rate_version` is null, and every rollup reports **coverage** — the share of calls that carried a verified rate — beside its total:

```
== cost per purpose ==
  classify        5 calls  $ 0.00580000
  embed          15 calls  $ 0.00024000
  synthesize      5 calls  $ 0.00000000  <-- only 0% priced
```

The last line is the feature. The most expensive call in the request contributes nothing to the total because nobody has priced that model yet, and the report says so rather than quietly returning a small number. `rollup.unpriced_models()` exists to be run on a schedule, because rate coverage rots silently as providers ship new models.

### 2. Logging never breaks the caller

Every failure inside `log()` is caught and routed to an `on_error` callback. A dropped telemetry row is an acceptable loss; a 500 caused by your telemetry table is not. Instrumentation that can take down the system it instruments fails precisely when that system is already under stress.

The one exception it will not swallow is *yours*: if the code inside `track()` raises, that propagates normally, after the failed call is logged. Failed calls are billed, and dropping them under-reports spend by exactly the amount you most want to see.

---

## This is deliberately not a pricing database

You supply rates in a TOML file you maintain. The library versions them and refuses to invent the rest.

```toml
version = "2026-07-28"

[models]
"some-model"        = { input_per_mtok = 0.80, output_per_mtok = 4.00 }
"model-i-havent-checked" = {}   # logs NULL, shows up as uncovered
```

Hardcoded prices go stale the moment a provider changes them, and a library that ships confident wrong numbers is worse than one that ships none. Bump `version` whenever a rate changes; it is stamped on every row priced under it, so re-pricing a model doesn't silently rewrite historical totals.

A half-configured entry (input rate but no output rate) is treated as unverified rather than half-guessed. It's the dangerous case, because it looks configured.

---

## Install

```bash
pip install llm-cost-ledger          # no required dependencies
pip install 'llm-cost-ledger[postgres]'   # if you want psycopg pulled in too
psql "$DATABASE_URL" -f schema.sql
```

`Ledger` takes a zero-argument callable returning a DBAPI connection, so it works with whatever pool you already run and hard-depends on no driver:

```python
Ledger(lambda: psycopg.connect(DSN))     # direct
Ledger(pool.connection)                  # pooled
```

## Reading it back

```python
from llm_cost_ledger import rollup

rollup.run(connect, rollup.by_purpose(since="2026-07-01"))
rollup.run(connect, rollup.by_tenant())            # is this customer profitable
rollup.run(connect, rollup.by_trace("req-8814"))   # itemize one unit of work
rollup.run(connect, rollup.unpriced_models())      # what is missing a rate
```

Each returns rows exposing `.calls`, `.known_cost_usd`, `.coverage` and `.is_complete`. Treat `known_cost_usd` as a **lower bound** whenever `coverage < 1.0` — the unpriced calls contribute an unknown amount, not an average one.

Query construction and execution are separate functions so the SQL is testable without a database, and so you can run these through your own pool.

## Schema

One table, four indexes, no extensions. Additive and safe to apply alongside an existing application schema. See [`schema.sql`](schema.sql).

The correlation columns are the ones that matter: `trace_id` ties together every call made while serving one unit of work, and `tenant_id` is what turns a spend total into a per-customer margin. Both are just text and neither is enforced — this library does not want to know what your unit of work is.

## Running the tests

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

46 tests, no database required. The suite uses a DBAPI test double rather than SQLite on purpose: these tests pin the exact SQL and parameter tuple handed to the driver, and a real engine would let a wrong-but-valid statement through. Column order in the INSERT is asserted explicitly, because a reordering that swaps two same-typed columns — `trace_id` and `tenant_id`, `prompt_tokens` and `completion_tokens` — corrupts data without ever failing.

`examples/quickstart.py` runs the whole thing against a real database with stubbed model calls.

## License

MIT.
