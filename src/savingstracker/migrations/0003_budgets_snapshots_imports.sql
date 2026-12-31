-- 0.4.0: depot securities value, net-worth snapshots, category budgets, alert bookkeeping,
-- stored bank-app sessions (Trade Republic in the web app), and corrected FinTS URLs.

ALTER TABLE accounts ADD COLUMN IF NOT EXISTS securities_value NUMERIC(14, 2);
ALTER TABLE accounts ADD COLUMN IF NOT EXISTS securities_value_at TIMESTAMPTZ;

ALTER TABLE bank_connections ADD COLUMN IF NOT EXISTS session_state_encrypted TEXT;

-- FinTS URLs shipped by releases before 0.3.0 that these banks do not serve.
UPDATE bank_connections SET fints_url = 'https://hbci.postbank.de/banking/hbci.do'
WHERE fints_url IN ('https://hbci.postbank.de/hbci', 'https://hbci.postbank.de/hbci/');
UPDATE bank_connections SET fints_url = 'https://hbci-01.hypovereinsbank.de/bank/hbci'
WHERE fints_url IN ('https://hbci-01.hypovereinsbank.de/hbci', 'https://hbci-01.hypovereinsbank.de/hbci/');
UPDATE bank_connections SET fints_url = 'https://fints.deutsche-bank.de/'
WHERE fints_url IN ('https://fints.deutsche-bank.de/fints', 'https://fints.deutsche-bank.de/fints/');

-- One row per account and day: cash balance and (for depots) securities market value.
CREATE TABLE account_value_snapshots (
    id VARCHAR(36) PRIMARY KEY,
    account_id VARCHAR(36) NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    snapshot_date DATE NOT NULL,
    cash_balance NUMERIC(14, 2),
    securities_value NUMERIC(14, 2),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ,
    CONSTRAINT uq_account_value_snapshots_account_date UNIQUE (account_id, snapshot_date)
);
CREATE INDEX ix_account_value_snapshots_account_id ON account_value_snapshots (account_id);

-- Monthly spending limit per expense category.
CREATE TABLE budgets (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    category_id VARCHAR(36) NOT NULL REFERENCES categories(id) ON DELETE CASCADE,
    monthly_limit NUMERIC(12, 2) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ,
    CONSTRAINT uq_budgets_user_category UNIQUE (user_id, category_id)
);
CREATE INDEX ix_budgets_user_id ON budgets (user_id);

-- Which budget / subscription alerts were already sent, so each is sent once.
CREATE TABLE alert_log (
    id VARCHAR(36) PRIMARY KEY,
    user_id VARCHAR(36) NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind VARCHAR(32) NOT NULL,
    alert_key VARCHAR(255) NOT NULL,
    message TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ,
    CONSTRAINT uq_alert_log_user_kind_key UNIQUE (user_id, kind, alert_key)
);
CREATE INDEX ix_alert_log_user_id ON alert_log (user_id);

-- account_balances gains the depot market value (columns appended; existing ones unchanged).
CREATE OR REPLACE VIEW account_balances AS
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
    MAX(t.transaction_date) AS last_transaction_date,
    a.securities_value,
    a.securities_value_at,
    (a.initial_balance + COALESCE(SUM(t.amount), 0) + COALESCE(a.securities_value, 0))::NUMERIC(14, 2)
        AS total_value
FROM accounts a
LEFT JOIN transactions t ON t.account_id = a.id
WHERE a.is_active
GROUP BY a.id;
