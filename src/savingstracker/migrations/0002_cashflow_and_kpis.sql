-- Align SQL cashflow views with classification.service.is_cashflow_relevant and add
-- monthly_category_totals and kpi_latest dashboard views.

DROP VIEW IF EXISTS kpi_latest;
DROP VIEW IF EXISTS monthly_category_totals;
DROP VIEW IF EXISTS monthly_cashflow;
DROP VIEW IF EXISTS transactions_enriched;

CREATE VIEW transactions_enriched AS
WITH base AS (
    SELECT
        t.id,
        t.account_id,
        a.user_id,
        a.name AS account_name,
        a.iban AS account_iban,
        a.currency,
        a.include_in_household,
        a.is_depot,
        a.is_active AS account_is_active,
        t.transaction_date,
        t.value_date,
        t.amount,
        t.description,
        t.counterparty,
        t.reference,
        t.category_id,
        c.name AS raw_category_name,
        COALESCE(c.name, 'Uncategorized') AS category_name,
        COALESCE(c.icon, '❓') AS category_icon,
        COALESCE(c.direction, CASE WHEN t.amount >= 0 THEN 'income' ELSE 'expense' END) AS category_direction,
        t.is_manually_classified,
        t.exclude_from_totals,
        t.created_at,
        EXISTS (
            SELECT 1
            FROM accounts ha
            WHERE ha.user_id = a.user_id
              AND ha.is_active
              AND ha.include_in_household
              AND NOT ha.is_depot
              AND ha.iban IS NOT NULL
              AND ha.iban <> ''
              AND POSITION(
                  UPPER(REPLACE(ha.iban, ' ', ''))
                  IN UPPER(
                      REGEXP_REPLACE(
                          COALESCE(t.counterparty, '') || ' '
                          || COALESCE(t.description, '') || ' '
                          || COALESCE(t.reference, ''),
                          '\s+',
                          '',
                          'g'
                      )
                  )
              ) > 0
        ) AS counterpart_is_household
    FROM transactions t
    JOIN accounts a ON a.id = t.account_id
    LEFT JOIN categories c ON c.id = t.category_id
),
evaluated AS (
    SELECT
        b.*,
        CASE
            WHEN NOT b.account_is_active
              OR NOT b.include_in_household
              OR b.is_depot
              OR b.exclude_from_totals
            THEN FALSE
            WHEN b.raw_category_name = 'Internal Transfer'
            THEN (NOT b.counterpart_is_household AND b.amount > 0)
            WHEN b.category_direction = 'transfer'
            THEN FALSE
            ELSE TRUE
        END AS counts_in_cashflow
    FROM base b
)
SELECT
    id,
    account_id,
    user_id,
    account_name,
    account_iban,
    currency,
    include_in_household,
    is_depot,
    transaction_date,
    value_date,
    amount,
    description,
    counterparty,
    reference,
    category_id,
    category_name,
    category_icon,
    category_direction,
    is_manually_classified,
    exclude_from_totals,
    created_at,
    counts_in_cashflow,
    CASE
        WHEN raw_category_name = 'Internal Transfer' AND counts_in_cashflow AND amount > 0
        THEN 'From personal accounts'
        ELSE category_name
    END AS display_category_name
FROM evaluated;

CREATE VIEW monthly_cashflow AS
SELECT
    user_id,
    date_trunc('month', transaction_date)::DATE AS month,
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
FROM transactions_enriched
WHERE counts_in_cashflow
GROUP BY user_id, date_trunc('month', transaction_date)::DATE
ORDER BY month DESC;

CREATE VIEW monthly_category_totals AS
WITH per_cat AS (
    SELECT
        user_id,
        date_trunc('month', transaction_date)::DATE AS month,
        CASE WHEN amount > 0 THEN 'income' ELSE 'expense' END AS flow,
        display_category_name AS category_name,
        MAX(category_icon) AS category_icon,
        SUM(ABS(amount))::NUMERIC(14, 2) AS total_amount,
        COUNT(*)::INTEGER AS transaction_count
    FROM transactions_enriched
    WHERE counts_in_cashflow
      AND amount <> 0
    GROUP BY
        user_id,
        date_trunc('month', transaction_date)::DATE,
        CASE WHEN amount > 0 THEN 'income' ELSE 'expense' END,
        display_category_name
)
SELECT
    user_id,
    month,
    flow,
    category_name,
    category_icon,
    total_amount,
    CASE
        WHEN SUM(total_amount) OVER (PARTITION BY user_id, month, flow) > 0
        THEN ROUND(
            (total_amount / SUM(total_amount) OVER (PARTITION BY user_id, month, flow)) * 100.0,
            2
        )::NUMERIC(6, 2)
        ELSE 0.00::NUMERIC(6, 2)
    END AS share_pct,
    transaction_count
FROM per_cat
ORDER BY month DESC, flow, total_amount DESC;

CREATE VIEW kpi_latest AS
SELECT DISTINCT ON (kd.id, ks.user_id)
    kd.id AS kpi_id,
    ks.user_id,
    kd.name,
    kd.description,
    kd.formula,
    kd.unit,
    kd.period,
    ks.period_start,
    ks.period_end,
    ks.value,
    ks.computed_at
FROM kpi_snapshots ks
JOIN kpi_definitions kd ON kd.id = ks.kpi_id
WHERE kd.is_active
ORDER BY kd.id, ks.user_id, ks.period_end DESC, ks.computed_at DESC;
