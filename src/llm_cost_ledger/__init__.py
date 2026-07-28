"""llm-cost-ledger — per-call token and cost capture for LLM applications.

Answers "what does this cost per unit of work" with a derivation instead of a guess.

    from llm_cost_ledger import Ledger, RateTable

    ledger = Ledger(connect, service_name="api", rates=RateTable.from_toml("rates.toml"))

    with ledger.track("anthropic", "claude-haiku-4-5", purpose="classify",
                      trace_id=req_id, tenant_id=account) as ev:
        resp = client.messages.create(...)
        ev.prompt_tokens = resp.usage.input_tokens
        ev.completion_tokens = resp.usage.output_tokens
"""

from .ledger import Ledger, UsageEvent, cost_to_float
from .rates import EMPTY, Rate, RateTable

__all__ = [
    "Ledger",
    "UsageEvent",
    "cost_to_float",
    "Rate",
    "RateTable",
    "EMPTY",
]
__version__ = "0.1.0"
