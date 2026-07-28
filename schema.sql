-- llm-cost-ledger: one row per model call.
-- Additive and standalone; safe to apply to an existing application database.

CREATE TABLE IF NOT EXISTS llm_usage_events (
    id                 bigserial PRIMARY KEY,

    -- Correlation. trace_id ties every call made while serving one unit of work,
    -- which is what makes a per-unit cost figure derivable rather than asserted.
    trace_id           text,
    tenant_id          text,
    service_name       text,

    provider           text NOT NULL,
    model              text NOT NULL,
    purpose            text,          -- classify | embed | synthesize | whatever you meter

    prompt_tokens      integer,
    completion_tokens  integer,
    total_tokens       integer,

    -- NULL means "rate not verified", NOT "free". Never write 0 for an unknown rate.
    estimated_cost_usd numeric(16,8),
    -- Which rate table produced the number above. NULL whenever the cost is NULL:
    -- stamping a version onto an unpriced row claims a pricing that never happened.
    rate_version       text,

    latency_ms         integer,
    success            boolean NOT NULL DEFAULT true,
    error_type         text,
    metadata           jsonb,
    created_at         timestamptz NOT NULL DEFAULT now(),

    CONSTRAINT llm_usage_cost_needs_version
        CHECK ((estimated_cost_usd IS NULL) = (rate_version IS NULL))
);

CREATE INDEX IF NOT EXISTS idx_llm_usage_trace
    ON llm_usage_events (trace_id);
CREATE INDEX IF NOT EXISTS idx_llm_usage_svc_tenant_time
    ON llm_usage_events (service_name, tenant_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_llm_usage_model_purpose
    ON llm_usage_events (model, purpose);

-- Finds rate-coverage rot: models being called with no verified price.
CREATE INDEX IF NOT EXISTS idx_llm_usage_unpriced
    ON llm_usage_events (model, created_at DESC)
    WHERE estimated_cost_usd IS NULL;
