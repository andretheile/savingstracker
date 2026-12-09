-- Initial schema for SavingsTracker.
-- Written to run cleanly as a plain role owning a single schema (no public.* qualifiers,
-- no database-level privileges required).

CREATE TABLE users (
    id VARCHAR(36) PRIMARY KEY,
    telegram_id BIGINT UNIQUE,
    name VARCHAR(255) NOT NULL,
    timezone VARCHAR(64) NOT NULL DEFAULT 'Europe/Berlin',
    preferences JSONB,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    telegram_bot_token_encrypted TEXT,
    telegram_bot_username VARCHAR(255),
    telegram_bot_name VARCHAR(255),
    telegram_allowed_user_ids VARCHAR(512) NOT NULL DEFAULT '',
    telegram_allowed_chat_ids VARCHAR(512) NOT NULL DEFAULT '',
    openrouter_api_key_encrypted TEXT,
    openrouter_model VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);

CREATE TABLE auth_identities (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email VARCHAR(255) NOT NULL UNIQUE,
    google_sub VARCHAR(255) UNIQUE,
    name VARCHAR(255) NOT NULL DEFAULT '',
    picture VARCHAR(1024),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);
CREATE INDEX ix_auth_identities_user_id ON auth_identities (user_id);

CREATE TABLE household_invites (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    email VARCHAR(255) NOT NULL UNIQUE,
    invited_by_email VARCHAR(255) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);
CREATE INDEX ix_household_invites_user_id ON household_invites (user_id);

CREATE TABLE accounts (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name VARCHAR(255) NOT NULL,
    iban VARCHAR(34),
    currency VARCHAR(3) NOT NULL DEFAULT 'EUR',
    initial_balance NUMERIC(12, 2) NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    include_in_household BOOLEAN NOT NULL DEFAULT TRUE,
    is_depot BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);
CREATE INDEX ix_accounts_user_id ON accounts (user_id);

CREATE TABLE bank_connections (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    bank_blz VARCHAR(16) NOT NULL,
    bank_name VARCHAR(255) NOT NULL DEFAULT '',
    fints_url VARCHAR(512) NOT NULL DEFAULT '',
    login_name VARCHAR(512) NOT NULL,
    pin_encrypted TEXT,
    adapter_type VARCHAR(32) NOT NULL DEFAULT 'fints',
    last_synced_at TIMESTAMPTZ,
    sync_status VARCHAR(32) NOT NULL DEFAULT 'idle',
    last_error TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);
CREATE INDEX ix_bank_connections_user_id ON bank_connections (user_id);

CREATE TABLE categories (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) REFERENCES users(id) ON DELETE CASCADE,
    parent_id VARCHAR(36) REFERENCES categories(id) ON DELETE SET NULL,
    name VARCHAR(128) NOT NULL,
    icon VARCHAR(8) NOT NULL DEFAULT '❓',
    direction VARCHAR(16) NOT NULL DEFAULT 'expense',
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);
CREATE INDEX ix_categories_user_id ON categories (user_id);

CREATE TABLE classification_rules (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category_id VARCHAR(36) NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    field VARCHAR(32) NOT NULL,
    operator VARCHAR(16) NOT NULL,
    value VARCHAR(512) NOT NULL,
    priority INTEGER NOT NULL DEFAULT 100,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);
CREATE INDEX ix_classification_rules_user_id ON classification_rules (user_id);

CREATE TABLE transactions (
    id VARCHAR(36) PRIMARY KEY,
    account_id VARCHAR(36) NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    category_id VARCHAR(36) REFERENCES categories(id) ON DELETE SET NULL,
    bank_connection_id VARCHAR(36) REFERENCES bank_connections(id) ON DELETE SET NULL,
    transaction_date DATE NOT NULL,
    value_date DATE,
    amount NUMERIC(12, 2) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    counterparty VARCHAR(512) NOT NULL DEFAULT '',
    reference VARCHAR(512) NOT NULL DEFAULT '',
    import_hash VARCHAR(64) UNIQUE,
    is_manually_classified BOOLEAN NOT NULL DEFAULT FALSE,
    exclude_from_totals BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);
CREATE INDEX ix_transactions_account_date ON transactions (account_id, transaction_date);
CREATE INDEX ix_transactions_category ON transactions (category_id);

CREATE TABLE kpi_definitions (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) REFERENCES users(id) ON DELETE CASCADE,
    name VARCHAR(128) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    formula TEXT NOT NULL,
    unit VARCHAR(16) NOT NULL DEFAULT '%',
    period VARCHAR(16) NOT NULL DEFAULT 'monthly',
    required_variables JSONB,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);
CREATE INDEX ix_kpi_definitions_user_id ON kpi_definitions (user_id);

CREATE TABLE kpi_snapshots (
    id VARCHAR(36) PRIMARY KEY,
    kpi_id VARCHAR(36) NOT NULL REFERENCES kpi_definitions(id) ON DELETE CASCADE,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    period_start DATE NOT NULL,
    period_end DATE NOT NULL,
    value NUMERIC(14, 4) NOT NULL,
    variable_values JSONB,
    computed_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX ix_kpi_snapshots_kpi_id ON kpi_snapshots (kpi_id);
CREATE INDEX ix_kpi_snapshots_user_id ON kpi_snapshots (user_id);

CREATE TABLE projection_configs (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name VARCHAR(128) NOT NULL DEFAULT 'My Savings Goal',
    annual_return_pct NUMERIC(5, 2) NOT NULL DEFAULT 7.0,
    inflation_pct NUMERIC(5, 2) NOT NULL DEFAULT 2.0,
    horizon_years INTEGER NOT NULL DEFAULT 20,
    monthly_contribution NUMERIC(12, 2),
    use_actual_savings BOOLEAN NOT NULL DEFAULT TRUE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ
);
CREATE INDEX ix_projection_configs_user_id ON projection_configs (user_id);

CREATE TABLE projection_snapshots (
    id VARCHAR(36) PRIMARY KEY,
    projection_id VARCHAR(36) NOT NULL REFERENCES projection_configs(id) ON DELETE CASCADE,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    computed_for_month DATE NOT NULL,
    current_savings_rate NUMERIC(6, 2) NOT NULL,
    monthly_contribution NUMERIC(12, 2) NOT NULL,
    projected_value_nominal NUMERIC(14, 2) NOT NULL,
    projected_value_real NUMERIC(14, 2) NOT NULL,
    scenarios JSONB,
    computed_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX ix_projection_snapshots_projection_id ON projection_snapshots (projection_id);
CREATE INDEX ix_projection_snapshots_user_id ON projection_snapshots (user_id);

CREATE TABLE monthly_reports (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    report_month DATE NOT NULL,
    report_data JSONB NOT NULL,
    sent_via_telegram BOOLEAN NOT NULL DEFAULT FALSE,
    sent_at TIMESTAMPTZ,
    computed_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX ix_monthly_reports_user_id ON monthly_reports (user_id);

-- Headless sync bookkeeping (last sync, auth state, backfill cursor). Never stores secrets.
CREATE TABLE sync_state (
    key TEXT PRIMARY KEY,
    value JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Stable read views for dashboards (e.g. Tilee widgets).

CREATE VIEW account_balances AS
SELECT
    a.id,
    a.user_id,
    a.name,
    a.iban,
    a.currency,
    a.include_in_household,
    a.is_depot,
    a.is_active,
    a.initial_balance,
    (a.initial_balance + COALESCE(SUM(t.amount), 0))::NUMERIC(14, 2) AS balance,
    COUNT(t.id)::INTEGER AS transaction_count,
    MAX(t.transaction_date) AS last_transaction_date
FROM accounts a
LEFT JOIN transactions t ON t.account_id = a.id
WHERE a.is_active
GROUP BY a.id;

CREATE VIEW transactions_enriched AS
SELECT
    t.id,
    t.account_id,
    a.user_id,
    a.name AS account_name,
    a.iban AS account_iban,
    a.currency,
    a.include_in_household,
    a.is_depot,
    t.transaction_date,
    t.value_date,
    t.amount,
    t.description,
    t.counterparty,
    t.reference,
    t.category_id,
    COALESCE(c.name, 'Uncategorized') AS category_name,
    COALESCE(c.icon, '❓') AS category_icon,
    COALESCE(c.direction, CASE WHEN t.amount >= 0 THEN 'income' ELSE 'expense' END) AS category_direction,
    t.is_manually_classified,
    t.exclude_from_totals,
    t.created_at
FROM transactions t
JOIN accounts a ON a.id = t.account_id
LEFT JOIN categories c ON c.id = t.category_id;

CREATE VIEW monthly_cashflow AS
WITH relevant AS (
    SELECT
        a.user_id,
        date_trunc('month', t.transaction_date)::DATE AS month,
        t.amount
    FROM transactions t
    JOIN accounts a ON a.id = t.account_id
    LEFT JOIN categories c ON c.id = t.category_id
    WHERE a.is_active
      AND a.include_in_household
      AND NOT a.is_depot
      AND NOT t.exclude_from_totals
      AND COALESCE(c.direction, '') <> 'transfer'
)
SELECT
    user_id,
    month,
    COALESCE(SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END), 0)::NUMERIC(14, 2) AS total_income,
    COALESCE(SUM(CASE WHEN amount < 0 THEN ABS(amount) ELSE 0 END), 0)::NUMERIC(14, 2) AS total_expense,
    COALESCE(SUM(amount), 0)::NUMERIC(14, 2) AS net_cashflow,
    CASE
        WHEN COALESCE(SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END), 0) > 0
        THEN ROUND(
            (
                COALESCE(SUM(amount), 0)
                / SUM(CASE WHEN amount > 0 THEN amount ELSE 0 END)
            ) * 100.0,
            2
        )::NUMERIC(6, 2)
        ELSE 0.00::NUMERIC(6, 2)
    END AS savings_rate_pct,
    COUNT(*)::INTEGER AS transaction_count
FROM relevant
GROUP BY user_id, month
ORDER BY month DESC;
