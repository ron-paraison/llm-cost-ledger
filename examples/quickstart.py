"""End-to-end example. Runs against a real Postgres.

    createdb ledger_demo
    psql ledger_demo -f schema.sql
    pip install 'psycopg[binary]'
    LEDGER_DSN=postgresql:///ledger_demo python examples/quickstart.py

No provider SDK or API key is needed — the model calls are stubbed, because the
point being demonstrated is the accounting, not the inference.
"""

import os
from decimal import Decimal

import psycopg

from llm_cost_ledger import Ledger, Rate, RateTable, rollup

DSN = os.environ["LEDGER_DSN"]

# Rates you have verified against your provider's pricing page, on a date you
# recorded. The version string travels with every row priced under it.
rates = RateTable(
    version="2026-07-28.demo",
    rates={
        "small-model": Rate(Decimal("0.80"), Decimal("4.00")),
        "embed-model": Rate(Decimal("0.02"), Decimal("0")),
        # Deliberately listed but unpriced, to show what unverified looks like
        # downstream: it does not vanish, it shows up as uncovered.
        "brand-new-model": None,
    },
)

ledger = Ledger(
    lambda: psycopg.connect(DSN),
    service_name="quickstart",
    rates=rates,
    on_error=lambda exc: print(f"[ledger] dropped an event: {type(exc).__name__}: {exc}"),
)


def handle_one_request(trace_id: str, tenant: str) -> None:
    """One unit of work, three model calls. The trace ID is what lets you add
    them up afterwards."""

    with ledger.track("demo", "small-model", purpose="classify",
                      trace_id=trace_id, tenant_id=tenant) as ev:
        ev.prompt_tokens, ev.completion_tokens = 1_200, 40

    for _ in range(3):
        with ledger.track("demo", "embed-model", purpose="embed",
                          trace_id=trace_id, tenant_id=tenant) as ev:
            ev.prompt_tokens, ev.completion_tokens = 800, 0

    with ledger.track("demo", "brand-new-model", purpose="synthesize",
                      trace_id=trace_id, tenant_id=tenant) as ev:
        ev.prompt_tokens, ev.completion_tokens = 4_000, 600


def main() -> None:
    connect = lambda: psycopg.connect(DSN)  # noqa: E731

    for i in range(5):
        handle_one_request(trace_id=f"req-{i}", tenant="acme")

    print("\n== cost per purpose ==")
    for row in rollup.run(connect, rollup.by_purpose()):
        flag = "" if row.is_complete else f"  <-- only {row.coverage:.0%} priced"
        print(f"  {row.key[0]:<12} {row.calls:>3} calls  ${row.known_cost_usd:>10}{flag}")

    print("\n== one unit of work, itemized ==")
    for row in rollup.run(connect, rollup.by_trace("req-0")):
        print(f"  {row.key[1]:<16} {row.key[2]:<12} ${row.known_cost_usd}")

    print("\n== models with no verified rate ==")
    with connect() as conn, conn.cursor() as cur:
        sql, params = rollup.unpriced_models()
        cur.execute(sql, params)
        for provider, model, calls, tokens, last_seen in cur.fetchall():
            print(f"  {provider}/{model}: {calls} calls, {tokens} tokens, last {last_seen:%Y-%m-%d}")

    print(
        "\nThe synthesize row is the point. It is the most expensive call in the\n"
        "request and it contributes $0 to the total, because nobody has priced it\n"
        "yet. The report says so instead of quietly reporting a low number."
    )


if __name__ == "__main__":
    main()
