import json
from decimal import Decimal

import pytest

from llm_cost_ledger import EMPTY, Ledger, Rate, RateTable, UsageEvent
from tests.conftest import FakeDB

PRICED = RateTable(
    version="test-v1",
    rates={"priced": Rate(Decimal("1.00"), Decimal("5.00")), "unverified": None},
)

# Column order in the INSERT. Pinned here so a reordering that silently swaps two
# same-typed columns (trace_id/tenant_id, prompt/completion tokens) fails loudly.
COLS = [
    "trace_id", "tenant_id", "service_name", "provider", "model", "purpose",
    "prompt_tokens", "completion_tokens", "total_tokens",
    "estimated_cost_usd", "rate_version", "latency_ms", "success",
    "error_type", "metadata",
]


def params_as_dict(db):
    return dict(zip(COLS, db.last_params))


class TestNeverBreaksTheCaller:
    """Guarantee 1. An instrumentation layer must not be able to take down the
    system it instruments."""

    def test_execute_failure_is_swallowed(self):
        db = FakeDB(fail_on_execute=RuntimeError("table is gone"))
        ledger = Ledger(db, rates=PRICED)
        assert ledger.log(UsageEvent(provider="p", model="priced")) is False

    def test_connection_failure_is_swallowed(self):
        db = FakeDB(fail_on_connect=OSError("no route to host"))
        assert Ledger(db, rates=PRICED).log(UsageEvent(provider="p", model="priced")) is False

    def test_on_error_receives_the_exception(self):
        seen = []
        db = FakeDB(fail_on_execute=RuntimeError("boom"))
        Ledger(db, rates=PRICED, on_error=seen.append).log(
            UsageEvent(provider="p", model="priced")
        )
        assert len(seen) == 1 and isinstance(seen[0], RuntimeError)

    def test_a_broken_on_error_handler_still_does_not_raise(self):
        def bad(_exc):
            raise ValueError("the error handler is also broken")

        db = FakeDB(fail_on_execute=RuntimeError("boom"))
        assert Ledger(db, rates=PRICED, on_error=bad).log(
            UsageEvent(provider="p", model="priced")
        ) is False

    def test_track_reraises_the_callers_exception(self, db):
        # Swallowing the *caller's* exception would be a different and worse bug:
        # the request would appear to succeed.
        ledger = Ledger(db, rates=PRICED)
        with pytest.raises(ZeroDivisionError):
            with ledger.track("p", "priced"):
                1 / 0
        assert len(db.calls) == 1  # and it still logged


class TestUnpricedWritesNull:
    """Guarantee 2."""

    def test_unverified_model_writes_null_cost(self, db):
        Ledger(db, rates=PRICED).log(
            UsageEvent(provider="p", model="unverified", prompt_tokens=9999)
        )
        assert params_as_dict(db)["estimated_cost_usd"] is None

    def test_unverified_model_writes_null_rate_version(self, db):
        # Stamping a version onto an unpriced row would claim that version priced it.
        Ledger(db, rates=PRICED).log(UsageEvent(provider="p", model="unverified"))
        assert params_as_dict(db)["rate_version"] is None

    def test_priced_model_writes_cost_and_version_together(self, db):
        Ledger(db, rates=PRICED).log(
            UsageEvent(provider="p", model="priced", prompt_tokens=1_000_000)
        )
        row = params_as_dict(db)
        assert row["estimated_cost_usd"] == Decimal("1.00000000")
        assert row["rate_version"] == "test-v1"

    def test_default_table_prices_nothing(self, db):
        Ledger(db).log(UsageEvent(provider="p", model="anything", prompt_tokens=1_000))
        assert params_as_dict(db)["estimated_cost_usd"] is None

    def test_cost_and_version_are_null_together(self, db):
        # Mirrors the CHECK constraint in schema.sql.
        for model in ("priced", "unverified"):
            Ledger(db, rates=PRICED).log(
                UsageEvent(provider="p", model=model, prompt_tokens=10)
            )
            row = params_as_dict(db)
            assert (row["estimated_cost_usd"] is None) == (row["rate_version"] is None)


class TestEventShape:
    def test_total_tokens_is_the_sum(self, db):
        Ledger(db, rates=PRICED).log(
            UsageEvent(provider="p", model="priced", prompt_tokens=7, completion_tokens=11)
        )
        assert params_as_dict(db)["total_tokens"] == 18

    def test_correlation_fields_are_not_transposed(self, db):
        Ledger(db, rates=PRICED, service_name="svc").log(
            UsageEvent(provider="p", model="priced", trace_id="TRACE", tenant_id="TENANT")
        )
        row = params_as_dict(db)
        assert (row["trace_id"], row["tenant_id"], row["service_name"]) == (
            "TRACE", "TENANT", "svc",
        )

    def test_metadata_is_json_encoded(self, db):
        Ledger(db, rates=PRICED).log(
            UsageEvent(provider="p", model="priced", metadata={"k": [1, 2]})
        )
        assert json.loads(params_as_dict(db)["metadata"]) == {"k": [1, 2]}

    def test_absent_metadata_is_null_not_empty_json(self, db):
        Ledger(db, rates=PRICED).log(UsageEvent(provider="p", model="priced"))
        assert params_as_dict(db)["metadata"] is None


class TestTrack:
    def test_records_latency(self, db):
        with Ledger(db, rates=PRICED).track("p", "priced"):
            pass
        assert params_as_dict(db)["latency_ms"] >= 0

    def test_token_counts_set_inside_the_block_are_logged(self, db):
        with Ledger(db, rates=PRICED).track("p", "priced") as ev:
            ev.prompt_tokens = 1_000_000
            ev.completion_tokens = 0
        row = params_as_dict(db)
        assert row["prompt_tokens"] == 1_000_000
        assert row["estimated_cost_usd"] == Decimal("1.00000000")

    def test_failed_call_is_still_recorded(self, db):
        # Failed calls are billed. Dropping them under-reports spend by exactly the
        # amount you most want to see.
        with pytest.raises(TimeoutError):
            with Ledger(db, rates=PRICED).track("p", "priced") as ev:
                ev.prompt_tokens = 500
                raise TimeoutError()
        row = params_as_dict(db)
        assert row["success"] is False
        assert row["error_type"] == "TimeoutError"
        assert row["prompt_tokens"] == 500

    def test_successful_call_marked_success(self, db):
        with Ledger(db, rates=PRICED).track("p", "priced"):
            pass
        row = params_as_dict(db)
        assert row["success"] is True and row["error_type"] is None
