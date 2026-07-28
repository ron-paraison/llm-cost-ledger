"""The read path: turn events into the numbers someone actually asks for.

Every query here reports **coverage** alongside its total — the share of calls that
carried a verified rate. A spend figure without coverage is unreadable: $4.10 across
1,000 calls means one thing at 100% coverage and something very different at 12%.

`unpriced_calls` is a first-class column for that reason, not a footnote.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Callable, Sequence

_COST_COLUMNS = """
        count(*)                                    AS calls,
        count(estimated_cost_usd)                   AS priced_calls,
        count(*) - count(estimated_cost_usd)        AS unpriced_calls,
        coalesce(sum(estimated_cost_usd), 0)        AS known_cost_usd,
        coalesce(sum(total_tokens), 0)              AS tokens
"""


@dataclass(frozen=True)
class Row:
    key: tuple
    calls: int
    priced_calls: int
    unpriced_calls: int
    known_cost_usd: Decimal
    tokens: int

    @property
    def coverage(self) -> float:
        """Share of calls with a verified rate, 0.0–1.0.

        Read `known_cost_usd` as a lower bound whenever this is below 1.0. It is not
        an estimate of the true total; the unpriced calls contribute an unknown
        amount, not an average one.
        """
        return 0.0 if self.calls == 0 else self.priced_calls / self.calls

    @property
    def is_complete(self) -> bool:
        return self.calls > 0 and self.unpriced_calls == 0


def _build(group_by: Sequence[str], since: str | None, tenant_id: str | None):
    where, params = ["created_at >= %s"], []
    params.append(since or "-infinity")
    if tenant_id is not None:
        where.append("tenant_id = %s")
        params.append(tenant_id)

    cols = ", ".join(group_by)
    sql = (
        f"SELECT {cols}, {_COST_COLUMNS} "
        f"FROM llm_usage_events "
        f"WHERE {' AND '.join(where)} "
        f"GROUP BY {cols} "
        f"ORDER BY known_cost_usd DESC, calls DESC"
    )
    return sql, tuple(params)


def by_purpose(since: str | None = None, tenant_id: str | None = None):
    """Cost per purpose. The one that answers 'what is actually expensive'."""
    return _build(["purpose"], since, tenant_id)


def by_model(since: str | None = None, tenant_id: str | None = None):
    return _build(["provider", "model"], since, tenant_id)


def by_tenant(since: str | None = None):
    """Cost per tenant. The one that answers 'is this customer profitable'."""
    return _build(["tenant_id"], since, None)


def by_day(since: str | None = None, tenant_id: str | None = None):
    return _build(["date_trunc('day', created_at)"], since, tenant_id)


def by_trace(trace_id: str):
    """Every model call made under one trace ID.

    This is the query that makes a unit-cost number defensible. 'Roughly two cents
    per resolution' is an assertion; a trace showing a classify call plus three
    embeddings plus a synthesis call, each with its tokens, is a derivation.
    """
    sql = (
        f"SELECT provider, model, purpose, {_COST_COLUMNS} "
        f"FROM llm_usage_events WHERE trace_id = %s "
        f"GROUP BY provider, model, purpose ORDER BY known_cost_usd DESC"
    )
    return sql, (trace_id,)


def unpriced_models(since: str | None = None):
    """Models producing NULL costs, worst offender first.

    Run this on a schedule. Rate coverage silently rots as providers ship new
    models, and the failure is invisible: totals keep looking reasonable while
    quietly excluding your newest and often most expensive traffic.
    """
    sql = (
        "SELECT provider, model, count(*) AS calls, "
        "coalesce(sum(total_tokens), 0) AS tokens, max(created_at) AS last_seen "
        "FROM llm_usage_events "
        "WHERE estimated_cost_usd IS NULL AND created_at >= %s "
        "GROUP BY provider, model ORDER BY calls DESC"
    )
    return sql, (since or "-infinity",)


def run(connect: Callable[[], Any], query: tuple[str, tuple]) -> list[Row]:
    """Execute a query built above and return typed rows.

    Kept separate from query construction so the SQL is testable without a
    database, and so you can run these through whatever pool you already have.
    """
    sql, params = query
    with connect() as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            fetched = cur.fetchall()

    rows = []
    for record in fetched:
        *key, calls, priced, unpriced, cost, tokens = record
        rows.append(
            Row(
                key=tuple(key),
                calls=calls,
                priced_calls=priced,
                unpriced_calls=unpriced,
                known_cost_usd=Decimal(str(cost)),
                tokens=tokens,
            )
        )
    return rows
