"""The write path: record one LLM call.

Two guarantees, in priority order:

1. **Logging never breaks the caller.** A telemetry table is not worth failing a
   user's request over. Every failure inside `log()` is swallowed and reported
   through `on_error`, never raised.
2. **Unpriced calls store NULL, never 0.** See `rates.py`.

Guarantee 1 is the one people get wrong. An instrumentation layer that can take
down the thing it instruments is worse than no instrumentation, because it fails
exactly when the system is already under stress.
"""

from __future__ import annotations

import json
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any, Callable, Iterator, Mapping

from .rates import EMPTY, RateTable

_INSERT = """
INSERT INTO llm_usage_events
    (trace_id, tenant_id, service_name, provider, model, purpose,
     prompt_tokens, completion_tokens, total_tokens,
     estimated_cost_usd, rate_version, latency_ms, success, error_type, metadata)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


@dataclass
class UsageEvent:
    """One model call. Token counts come from the provider response, not from a
    local tokenizer — a local estimate disagrees with the invoice, and the invoice
    is what you are trying to explain."""

    provider: str
    model: str
    purpose: str | None = None
    trace_id: str | None = None
    tenant_id: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    latency_ms: int | None = None
    success: bool = True
    error_type: str | None = None
    metadata: Mapping[str, Any] | None = field(default=None)

    @property
    def total_tokens(self) -> int:
        return (self.prompt_tokens or 0) + (self.completion_tokens or 0)


class Ledger:
    """Writes usage events to Postgres.

    `connect` is any zero-argument callable returning a DBAPI connection used as a
    context manager. That indirection is deliberate: it keeps this library free of
    a hard driver dependency and lets you hand it a pooled connection, a test
    double, or a psycopg connection without changing anything here.
    """

    def __init__(
        self,
        connect: Callable[[], Any],
        *,
        service_name: str = "unknown",
        rates: RateTable = EMPTY,
        on_error: Callable[[BaseException], None] | None = None,
    ):
        self._connect = connect
        self.service_name = service_name
        self.rates = rates
        self._on_error = on_error

    def log(self, event: UsageEvent) -> bool:
        """Record one event. Returns True on success, False on any failure.

        Never raises. The boolean exists so tests and callers that genuinely care
        can check, without anyone being forced to.
        """
        try:
            cost = self.rates.estimate(
                event.model, event.prompt_tokens or 0, event.completion_tokens or 0
            )
            # A rate_version on a NULL cost would imply that version priced the
            # call. It didn't. Stamp the version only when it produced a number.
            rate_version = self.rates.version if cost is not None else None

            params = (
                event.trace_id,
                event.tenant_id,
                self.service_name,
                event.provider,
                event.model,
                event.purpose,
                event.prompt_tokens,
                event.completion_tokens,
                event.total_tokens,
                cost,
                rate_version,
                event.latency_ms,
                event.success,
                event.error_type,
                json.dumps(dict(event.metadata)) if event.metadata else None,
            )

            with self._connect() as conn:
                with conn.cursor() as cur:
                    cur.execute(_INSERT, params)
            return True
        except BaseException as exc:  # noqa: BLE001 - deliberate catch-all, see module docstring
            if self._on_error is not None:
                try:
                    self._on_error(exc)
                except BaseException:  # noqa: BLE001
                    pass
            return False

    @contextmanager
    def track(
        self,
        provider: str,
        model: str,
        *,
        purpose: str | None = None,
        trace_id: str | None = None,
        tenant_id: str | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> Iterator[UsageEvent]:
        """Time a call and log it, including when it raises.

            with ledger.track("anthropic", "claude-haiku-4-5", purpose="classify") as ev:
                resp = client.messages.create(...)
                ev.prompt_tokens = resp.usage.input_tokens
                ev.completion_tokens = resp.usage.output_tokens

        A failed call still gets a row, with success=False and the exception type.
        Failed calls cost money too — dropping them under-reports spend by exactly
        the amount you most want to know about.
        """
        event = UsageEvent(
            provider=provider,
            model=model,
            purpose=purpose,
            trace_id=trace_id,
            tenant_id=tenant_id,
            metadata=metadata,
        )
        started = time.monotonic()
        try:
            yield event
        except BaseException as exc:  # noqa: BLE001
            event.success = False
            event.error_type = type(exc).__name__
            raise
        finally:
            event.latency_ms = int((time.monotonic() - started) * 1000)
            self.log(event)


def cost_to_float(cost: Decimal | None) -> float | None:
    """Convenience for display only. Do not round-trip money through float."""
    return None if cost is None else float(cost)
