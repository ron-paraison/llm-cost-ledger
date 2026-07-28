from decimal import Decimal

from llm_cost_ledger import rollup
from tests.conftest import FakeDB


class TestQueryConstruction:
    def test_by_purpose_groups_by_purpose(self):
        sql, params = rollup.by_purpose()
        assert "GROUP BY purpose" in sql
        assert params == ("-infinity",)

    def test_since_is_parameterized_not_interpolated(self):
        sql, params = rollup.by_purpose(since="2026-01-01")
        assert "2026-01-01" not in sql
        assert params == ("2026-01-01",)

    def test_tenant_filter_appends_a_bound_parameter(self):
        sql, params = rollup.by_model(since="2026-01-01", tenant_id="acme")
        assert "tenant_id = %s" in sql
        assert params == ("2026-01-01", "acme")

    def test_tenant_filter_absent_when_not_requested(self):
        sql, _ = rollup.by_model()
        assert "tenant_id = %s" not in sql

    def test_by_trace_binds_the_trace_id(self):
        sql, params = rollup.by_trace("abc-123")
        assert "abc-123" not in sql
        assert params == ("abc-123",)

    def test_every_query_reports_coverage_columns(self):
        # A total without its coverage is unreadable, so no aggregate query is
        # allowed to omit them.
        for query in (
            rollup.by_purpose(),
            rollup.by_model(),
            rollup.by_tenant(),
            rollup.by_day(),
            rollup.by_trace("t"),
        ):
            sql = query[0]
            assert "priced_calls" in sql
            assert "unpriced_calls" in sql

    def test_unpriced_models_selects_only_null_costs(self):
        sql, _ = rollup.unpriced_models()
        assert "estimated_cost_usd IS NULL" in sql


class TestRowInterpretation:
    def _rows(self, records):
        return rollup.run(FakeDB(rows=records), rollup.by_purpose())

    def test_full_coverage(self):
        row = self._rows([("classify", 10, 10, 0, Decimal("1.50"), 5000)])[0]
        assert row.key == ("classify",)
        assert row.coverage == 1.0
        assert row.is_complete is True
        assert row.known_cost_usd == Decimal("1.50")

    def test_partial_coverage_is_flagged_incomplete(self):
        # $1.50 across 100 calls means something very different when only 12 of
        # them were priced.
        row = self._rows([("classify", 100, 12, 88, Decimal("1.50"), 60000)])[0]
        assert row.coverage == 0.12
        assert row.is_complete is False

    def test_zero_calls_does_not_divide_by_zero(self):
        row = self._rows([("classify", 0, 0, 0, Decimal("0"), 0)])[0]
        assert row.coverage == 0.0
        assert row.is_complete is False

    def test_multi_column_key_preserved(self):
        rows = rollup.run(
            FakeDB(rows=[("anthropic", "m1", 3, 3, 0, Decimal("0.10"), 900)]),
            rollup.by_model(),
        )
        assert rows[0].key == ("anthropic", "m1")

    def test_cost_stays_decimal(self):
        row = self._rows([("classify", 1, 1, 0, "0.00000123", 10)])[0]
        assert row.known_cost_usd == Decimal("0.00000123")
        assert isinstance(row.known_cost_usd, Decimal)
