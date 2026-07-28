from decimal import Decimal

import pytest

from llm_cost_ledger import EMPTY, Rate, RateTable

PRICED = RateTable(
    version="test-v1",
    rates={
        "priced": Rate(Decimal("1.00"), Decimal("5.00")),
        "free-output": Rate(Decimal("0.02"), Decimal("0")),
        "listed-unverified": None,
    },
)


class TestUnpricedIsNullNotZero:
    """The rule the whole library exists to enforce."""

    def test_unverified_model_returns_none(self):
        assert PRICED.estimate("listed-unverified", 1000, 1000) is None

    def test_unknown_model_returns_none(self):
        assert PRICED.estimate("never-heard-of-it", 1000, 1000) is None

    def test_none_is_distinguishable_from_a_genuine_zero(self):
        # A real call with zero tokens costs exactly nothing, and that is a fact
        # worth recording. An unpriced call costs an unknown amount. If both
        # returned 0 the ledger could not tell them apart.
        genuine_zero = PRICED.estimate("priced", 0, 0)
        unknown = PRICED.estimate("listed-unverified", 0, 0)
        assert genuine_zero == Decimal("0")
        assert unknown is None
        assert genuine_zero is not None

    def test_empty_table_prices_nothing(self):
        assert EMPTY.estimate("anything", 10_000, 10_000) is None

    def test_is_priced_reports_the_difference(self):
        assert PRICED.is_priced("priced") is True
        assert PRICED.is_priced("listed-unverified") is False
        assert PRICED.is_priced("unknown") is False


class TestEstimate:
    def test_input_and_output_priced_separately(self):
        # 1M in @ $1.00 + 1M out @ $5.00
        assert PRICED.estimate("priced", 1_000_000, 1_000_000) == Decimal("6.00000000")

    def test_sub_cent_precision_is_preserved(self):
        # 1,000 in @ $1/Mtok = $0.001. Rounding to cents would record this as 0.00
        # and a million such calls would vanish from the total.
        assert PRICED.estimate("priced", 1_000, 0) == Decimal("0.00100000")

    def test_zero_output_rate_is_honored(self):
        assert PRICED.estimate("free-output", 1_000_000, 999_999) == Decimal("0.02000000")

    def test_negative_tokens_rejected(self):
        with pytest.raises(ValueError):
            PRICED.estimate("priced", -1, 0)


class TestRateTable:
    def test_version_is_required(self):
        with pytest.raises(ValueError):
            RateTable(version="", rates={})

    def test_unpriced_models_listed(self):
        assert PRICED.unpriced_models() == ["listed-unverified"]

    def test_negative_rate_rejected(self):
        with pytest.raises(ValueError):
            Rate(Decimal("-1"), Decimal("1"))

    def test_float_rate_rejected(self):
        # Money through binary float is how totals drift. Force Decimal at the door.
        with pytest.raises(TypeError):
            Rate(1.0, 5.0)


class TestFromToml:
    def _write(self, tmp_path, body):
        p = tmp_path / "rates.toml"
        p.write_text(body)
        return p

    def test_loads_verified_and_unverified(self, tmp_path):
        table = RateTable.from_toml(
            self._write(
                tmp_path,
                'version = "2026-01-01"\n'
                "[models]\n"
                '"a" = { input_per_mtok = 3.0, output_per_mtok = 15.0 }\n'
                '"b" = {}\n',
            )
        )
        assert table.version == "2026-01-01"
        assert table.estimate("a", 1_000_000, 0) == Decimal("3.00000000")
        assert table.estimate("b", 1_000_000, 0) is None

    def test_half_configured_rate_is_treated_as_unverified(self, tmp_path):
        # The dangerous case: it looks configured. Guessing the missing half would
        # produce a confident number from an incomplete fact.
        table = RateTable.from_toml(
            self._write(
                tmp_path,
                'version = "v"\n[models]\n"half" = { input_per_mtok = 3.0 }\n',
            )
        )
        assert table.estimate("half", 1_000_000, 1_000_000) is None

    def test_missing_version_rejected(self, tmp_path):
        with pytest.raises(ValueError):
            RateTable.from_toml(self._write(tmp_path, "[models]\n"))
