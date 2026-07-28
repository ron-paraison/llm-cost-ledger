"""Model rate tables and cost estimation.

The central rule of this module: **an unverified rate produces None, never 0.0.**

A zero cost is a claim that the call was free. A null cost is an admission that we
don't know what it cost. Those are different facts, and collapsing them makes a
spend report quietly wrong in the direction that looks best — which is the direction
nobody audits.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Mapping

# Cost is stored to 8 decimal places. A single cheap call can cost less than a
# cent, and rounding to cents at write time destroys the per-call signal that
# makes this table worth keeping.
_QUANTUM = Decimal("0.00000001")


@dataclass(frozen=True)
class Rate:
    """USD per 1,000,000 tokens."""

    input_per_mtok: Decimal
    output_per_mtok: Decimal

    def __post_init__(self) -> None:
        for field in ("input_per_mtok", "output_per_mtok"):
            value = getattr(self, field)
            if not isinstance(value, Decimal):
                raise TypeError(f"{field} must be Decimal, got {type(value).__name__}")
            if value < 0:
                raise ValueError(f"{field} must not be negative")


class RateTable:
    """A versioned set of model rates.

    The version string is stamped onto every row the ledger writes. Without it,
    re-pricing a model silently rewrites the meaning of historical rows: you can no
    longer tell an old estimate made under old rates from a current one, and the
    total stops being reproducible.
    """

    def __init__(self, version: str, rates: Mapping[str, Rate | None]):
        if not version or not version.strip():
            raise ValueError("RateTable requires a non-empty version string")
        self.version = version
        self._rates: dict[str, Rate | None] = dict(rates)

    def __contains__(self, model: str) -> bool:
        return model in self._rates

    def is_priced(self, model: str) -> bool:
        """True only if the model is known AND has a verified rate."""
        return self._rates.get(model) is not None

    def estimate(
        self, model: str, prompt_tokens: int, completion_tokens: int
    ) -> Decimal | None:
        """Estimated USD, or None when the rate is unverified or the model unknown.

        None is a valid, meaningful result. Callers must store it as SQL NULL and
        must not coerce it to zero.
        """
        if prompt_tokens < 0 or completion_tokens < 0:
            raise ValueError("token counts must not be negative")

        rate = self._rates.get(model)
        if rate is None:
            return None

        cost = (
            Decimal(prompt_tokens) / Decimal(1_000_000) * rate.input_per_mtok
            + Decimal(completion_tokens) / Decimal(1_000_000) * rate.output_per_mtok
        )
        return cost.quantize(_QUANTUM, rounding=ROUND_HALF_UP)

    def unpriced_models(self) -> list[str]:
        """Models present in the table with no verified rate. Surface these."""
        return sorted(m for m, r in self._rates.items() if r is None)

    @classmethod
    def from_toml(cls, path: str | Path) -> "RateTable":
        """Load from a TOML file. See rates.example.toml for the shape.

        Rates live in config rather than in code on purpose. This library is not a
        pricing database — provider prices change, and a hardcoded table would ship
        stale numbers to every user who forgot to upgrade. You supply the rates you
        have verified; the library versions them and refuses to invent the rest.
        """
        import tomllib

        with open(path, "rb") as fh:
            raw = tomllib.load(fh)

        version = raw.get("version")
        if not version:
            raise ValueError(f"{path}: missing required top-level 'version'")

        rates: dict[str, Rate | None] = {}
        for model, entry in (raw.get("models") or {}).items():
            if entry is None or entry == {}:
                rates[model] = None
                continue
            if "input_per_mtok" not in entry or "output_per_mtok" not in entry:
                # Present but incomplete is the dangerous case: it looks configured.
                # Treat it as unverified rather than guessing the missing half.
                rates[model] = None
                continue
            rates[model] = Rate(
                Decimal(str(entry["input_per_mtok"])),
                Decimal(str(entry["output_per_mtok"])),
            )
        return cls(version=version, rates=rates)


EMPTY = RateTable(version="unconfigured", rates={})
"""Default table. Every model is unpriced, so every cost logs as NULL.

This is the correct default. A library that ships with guessed prices produces
confident, wrong spend reports on day one.
"""
