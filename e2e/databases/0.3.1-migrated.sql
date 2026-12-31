SELECT pg_catalog.set_config('search_path', '', false);
CREATE VIEW public.account_balances AS
SELECT
    NULL::character varying(36) AS id,
    NULL::character varying(36) AS user_id,
    NULL::character varying(255) AS name,
    NULL::character varying(34) AS iban,
    NULL::character varying(3) AS currency,
    NULL::boolean AS include_in_household,
    NULL::boolean AS is_depot,
    NULL::boolean AS is_active,
    NULL::numeric(12,2) AS initial_balance,
    NULL::numeric(14,2) AS balance,
    NULL::integer AS transaction_count,
    NULL::date AS last_transaction_date;
CREATE TABLE public.accounts (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    name character varying(255) NOT NULL,
    iban character varying(34),
    currency character varying(3) DEFAULT 'EUR'::character varying NOT NULL,
    initial_balance numeric(12,2) DEFAULT 0 NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    include_in_household boolean DEFAULT true NOT NULL,
    is_depot boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.auth_identities (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    email character varying(255) NOT NULL,
    google_sub character varying(255),
    name character varying(255) DEFAULT ''::character varying NOT NULL,
    picture character varying(1024),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.bank_connections (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    bank_blz character varying(16) NOT NULL,
    bank_name character varying(255) DEFAULT ''::character varying NOT NULL,
    fints_url character varying(512) DEFAULT ''::character varying NOT NULL,
    login_name character varying(512) NOT NULL,
    pin_encrypted text,
    adapter_type character varying(32) DEFAULT 'fints'::character varying NOT NULL,
    last_synced_at timestamp with time zone,
    sync_status character varying(32) DEFAULT 'idle'::character varying NOT NULL,
    last_error text,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.categories (
    id character varying(36) NOT NULL,
    user_id character varying(36),
    parent_id character varying(36),
    name character varying(128) NOT NULL,
    icon character varying(8) DEFAULT '❓'::character varying NOT NULL,
    direction character varying(16) DEFAULT 'expense'::character varying NOT NULL,
    sort_order integer DEFAULT 0 NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.classification_rules (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    category_id character varying(36) NOT NULL,
    field character varying(32) NOT NULL,
    operator character varying(16) NOT NULL,
    value character varying(512) NOT NULL,
    priority integer DEFAULT 100 NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.household_invites (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    email character varying(255) NOT NULL,
    invited_by_email character varying(255) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.kpi_definitions (
    id character varying(36) NOT NULL,
    user_id character varying(36),
    name character varying(128) NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    formula text NOT NULL,
    unit character varying(16) DEFAULT '%'::character varying NOT NULL,
    period character varying(16) DEFAULT 'monthly'::character varying NOT NULL,
    required_variables jsonb,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.kpi_snapshots (
    id character varying(36) NOT NULL,
    kpi_id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    period_start date NOT NULL,
    period_end date NOT NULL,
    value numeric(14,4) NOT NULL,
    variable_values jsonb,
    computed_at timestamp with time zone NOT NULL
);
CREATE VIEW public.kpi_latest AS
 SELECT DISTINCT ON (kd.id, ks.user_id) kd.id AS kpi_id,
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
   FROM (public.kpi_snapshots ks
     JOIN public.kpi_definitions kd ON (((kd.id)::text = (ks.kpi_id)::text)))
  WHERE kd.is_active
  ORDER BY kd.id, ks.user_id, ks.period_end DESC, ks.computed_at DESC;
CREATE TABLE public.transactions (
    id character varying(36) NOT NULL,
    account_id character varying(36) NOT NULL,
    category_id character varying(36),
    bank_connection_id character varying(36),
    transaction_date date NOT NULL,
    value_date date,
    amount numeric(12,2) NOT NULL,
    description text DEFAULT ''::text NOT NULL,
    counterparty character varying(512) DEFAULT ''::character varying NOT NULL,
    reference character varying(512) DEFAULT ''::character varying NOT NULL,
    import_hash character varying(64),
    is_manually_classified boolean DEFAULT false NOT NULL,
    exclude_from_totals boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
CREATE VIEW public.transactions_enriched AS
 WITH base AS (
         SELECT t.id,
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
            COALESCE(c.name, 'Uncategorized'::character varying) AS category_name,
            COALESCE(c.icon, '❓'::character varying) AS category_icon,
            COALESCE(c.direction, (
                CASE
                    WHEN (t.amount >= (0)::numeric) THEN 'income'::text
                    ELSE 'expense'::text
                END)::character varying) AS category_direction,
            t.is_manually_classified,
            t.exclude_from_totals,
            t.created_at,
            (EXISTS ( SELECT 1
                   FROM public.accounts ha
                  WHERE (((ha.user_id)::text = (a.user_id)::text) AND ha.is_active AND ha.include_in_household AND (NOT ha.is_depot) AND (ha.iban IS NOT NULL) AND ((ha.iban)::text <> ''::text) AND (POSITION((upper(replace((ha.iban)::text, ' '::text, ''::text))) IN (upper(regexp_replace((((((COALESCE(t.counterparty, ''::character varying))::text || ' '::text) || COALESCE(t.description, ''::text)) || ' '::text) || (COALESCE(t.reference, ''::character varying))::text), '\s+'::text, ''::text, 'g'::text)))) > 0)))) AS counterpart_is_household
           FROM ((public.transactions t
             JOIN public.accounts a ON (((a.id)::text = (t.account_id)::text)))
             LEFT JOIN public.categories c ON (((c.id)::text = (t.category_id)::text)))
        ), evaluated AS (
         SELECT b.id,
            b.account_id,
            b.user_id,
            b.account_name,
            b.account_iban,
            b.currency,
            b.include_in_household,
            b.is_depot,
            b.account_is_active,
            b.transaction_date,
            b.value_date,
            b.amount,
            b.description,
            b.counterparty,
            b.reference,
            b.category_id,
            b.raw_category_name,
            b.category_name,
            b.category_icon,
            b.category_direction,
            b.is_manually_classified,
            b.exclude_from_totals,
            b.created_at,
            b.counterpart_is_household,
                CASE
                    WHEN ((NOT b.account_is_active) OR (NOT b.include_in_household) OR b.is_depot OR b.exclude_from_totals) THEN false
                    WHEN ((b.raw_category_name)::text = 'Internal Transfer'::text) THEN ((NOT b.counterpart_is_household) AND (b.amount > (0)::numeric))
                    WHEN ((b.category_direction)::text = 'transfer'::text) THEN false
                    ELSE true
                END AS counts_in_cashflow
           FROM base b
        )
 SELECT id,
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
            WHEN (((raw_category_name)::text = 'Internal Transfer'::text) AND counts_in_cashflow AND (amount > (0)::numeric)) THEN 'From personal accounts'::character varying
            ELSE category_name
        END AS display_category_name
   FROM evaluated;
CREATE VIEW public.monthly_cashflow AS
 SELECT user_id,
    (date_trunc('month'::text, (transaction_date)::timestamp with time zone))::date AS month,
    (COALESCE(sum(
        CASE
            WHEN (amount > (0)::numeric) THEN amount
            ELSE (0)::numeric
        END), (0)::numeric))::numeric(14,2) AS total_income,
    (COALESCE(sum(
        CASE
            WHEN (amount < (0)::numeric) THEN abs(amount)
            ELSE (0)::numeric
        END), (0)::numeric))::numeric(14,2) AS total_expense,
    (COALESCE(sum(amount), (0)::numeric))::numeric(14,2) AS net_cashflow,
        CASE
            WHEN (COALESCE(sum(
            CASE
                WHEN (amount > (0)::numeric) THEN amount
                ELSE (0)::numeric
            END), (0)::numeric) > (0)::numeric) THEN (round(((COALESCE(sum(amount), (0)::numeric) / sum(
            CASE
                WHEN (amount > (0)::numeric) THEN amount
                ELSE (0)::numeric
            END)) * 100.0), 2))::numeric(6,2)
            ELSE 0.00::numeric(6,2)
        END AS savings_rate_pct,
    (count(*))::integer AS transaction_count
   FROM public.transactions_enriched
  WHERE counts_in_cashflow
  GROUP BY user_id, ((date_trunc('month'::text, (transaction_date)::timestamp with time zone))::date)
  ORDER BY ((date_trunc('month'::text, (transaction_date)::timestamp with time zone))::date) DESC;
CREATE VIEW public.monthly_category_totals AS
 WITH per_cat AS (
         SELECT transactions_enriched.user_id,
            (date_trunc('month'::text, (transactions_enriched.transaction_date)::timestamp with time zone))::date AS month,
                CASE
                    WHEN (transactions_enriched.amount > (0)::numeric) THEN 'income'::text
                    ELSE 'expense'::text
                END AS flow,
            transactions_enriched.display_category_name AS category_name,
            max((transactions_enriched.category_icon)::text) AS category_icon,
            (sum(abs(transactions_enriched.amount)))::numeric(14,2) AS total_amount,
            (count(*))::integer AS transaction_count
           FROM public.transactions_enriched
          WHERE (transactions_enriched.counts_in_cashflow AND (transactions_enriched.amount <> (0)::numeric))
          GROUP BY transactions_enriched.user_id, ((date_trunc('month'::text, (transactions_enriched.transaction_date)::timestamp with time zone))::date),
                CASE
                    WHEN (transactions_enriched.amount > (0)::numeric) THEN 'income'::text
                    ELSE 'expense'::text
                END, transactions_enriched.display_category_name
        )
 SELECT user_id,
    month,
    flow,
    category_name,
    category_icon,
    total_amount,
        CASE
            WHEN (sum(total_amount) OVER (PARTITION BY user_id, month, flow) > (0)::numeric) THEN (round(((total_amount / sum(total_amount) OVER (PARTITION BY user_id, month, flow)) * 100.0), 2))::numeric(6,2)
            ELSE 0.00::numeric(6,2)
        END AS share_pct,
    transaction_count
   FROM per_cat
  ORDER BY month DESC, flow, total_amount DESC;
CREATE TABLE public.monthly_reports (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    report_month date NOT NULL,
    report_data jsonb NOT NULL,
    sent_via_telegram boolean DEFAULT false NOT NULL,
    sent_at timestamp with time zone,
    computed_at timestamp with time zone NOT NULL
);
CREATE TABLE public.projection_configs (
    id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    name character varying(128) DEFAULT 'My Savings Goal'::character varying NOT NULL,
    annual_return_pct numeric(5,2) DEFAULT 7.0 NOT NULL,
    inflation_pct numeric(5,2) DEFAULT 2.0 NOT NULL,
    horizon_years integer DEFAULT 20 NOT NULL,
    monthly_contribution numeric(12,2),
    use_actual_savings boolean DEFAULT true NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.projection_snapshots (
    id character varying(36) NOT NULL,
    projection_id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    computed_for_month date NOT NULL,
    current_savings_rate numeric(6,2) NOT NULL,
    monthly_contribution numeric(12,2) NOT NULL,
    projected_value_nominal numeric(14,2) NOT NULL,
    projected_value_real numeric(14,2) NOT NULL,
    scenarios jsonb,
    computed_at timestamp with time zone NOT NULL
);
CREATE TABLE public.schema_migrations (
    version integer NOT NULL,
    name text NOT NULL,
    checksum text NOT NULL,
    applied_at timestamp with time zone DEFAULT now() NOT NULL
);
CREATE TABLE public.sync_state (
    key text NOT NULL,
    value jsonb NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);
CREATE TABLE public.users (
    id character varying(36) NOT NULL,
    telegram_id bigint,
    name character varying(255) NOT NULL,
    timezone character varying(64) DEFAULT 'Europe/Berlin'::character varying NOT NULL,
    preferences jsonb,
    is_active boolean DEFAULT true NOT NULL,
    telegram_bot_token_encrypted text,
    telegram_bot_username character varying(255),
    telegram_bot_name character varying(255),
    telegram_allowed_user_ids character varying(512) DEFAULT ''::character varying NOT NULL,
    telegram_allowed_chat_ids character varying(512) DEFAULT ''::character varying NOT NULL,
    openrouter_api_key_encrypted text,
    openrouter_model character varying(128),
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone
);
INSERT INTO public.accounts VALUES ('6a40d177-f441-493f-b4a8-5ac9255dc7d2', '00000000-0000-4000-8000-0000000a11a0', 'DKB (1111)', 'DE02120300000000001111', 'EUR', 211.50, true, true, false, '2026-12-31 08:25:42.104276+00', '2026-12-31 08:25:42.147971+00');
INSERT INTO public.accounts VALUES ('9d05923e-f2c4-418f-be71-dafe4acdc7c1', '00000000-0000-4000-8000-0000000a11a0', 'DKB (2222)', 'DE02120300000000002222', 'EUR', 5000.00, true, false, false, '2026-12-31 08:25:42.149678+00', '2026-12-31 08:25:48.444572+00');
INSERT INTO public.auth_identities VALUES ('3e213e2c-47ef-41b2-a645-47393de2242b', '00000000-0000-4000-8000-0000000a11a0', 'anna@example.com', 'anna@example.com', 'Anna', NULL, '2026-12-31 08:25:40.435454+00', NULL);
INSERT INTO public.bank_connections VALUES ('00000000-0000-4000-8000-00000000d4b0', '00000000-0000-4000-8000-0000000a11a0', '12030000', 'DKB', 'https://fints.dkb.de/fints', 'gAAAAABrNhGGaSHuEt-M5ALTSBeayB_b9j67jfsTstHskMAAlXBjCfNxjjuic2weLEuCqPyg48C4itFRWwIxFZBiRXaghmJfnPEWCZskA8R7vGnvqBJFXmo=', 'gAAAAABrNhGG6T7Th1NtHIhcw0fq9VXuEOPPX73-Ma3pQmo4qWlJgSsDNhrtRyvq0iAEwrszVYs9DPA8gl7PzZoGt5SYB3wS7A==', 'fints', NULL, 'idle', NULL, true, '2026-12-31 08:25:41.606884+00', '2026-12-31 08:25:42.101235+00');
INSERT INTO public.categories VALUES ('92206ed9-fa31-485d-a880-cfc3226708f6', NULL, NULL, 'Salary', '💰', 'income', 1, '2026-12-31 08:25:39.20758+00', NULL);
INSERT INTO public.categories VALUES ('7a552b53-3468-4d5c-84aa-b5bf62faa8ab', NULL, NULL, 'Freelance', '💼', 'income', 2, '2026-12-31 08:25:39.207589+00', NULL);
INSERT INTO public.categories VALUES ('44aa0d09-aa4c-4e35-9328-1751ec7234b3', NULL, NULL, 'Other Income', '💵', 'income', 3, '2026-12-31 08:25:39.207591+00', NULL);
INSERT INTO public.categories VALUES ('e2a07a43-0c87-40e5-bca6-2fe1b6c71e82', NULL, NULL, 'Rent & Housing', '🏠', 'expense', 10, '2026-12-31 08:25:39.207593+00', NULL);
INSERT INTO public.categories VALUES ('cfca399b-2f00-4dc2-8b43-ea462040a9c3', NULL, NULL, 'Groceries', '🛒', 'expense', 11, '2026-12-31 08:25:39.207595+00', NULL);
INSERT INTO public.categories VALUES ('1b9b4ac1-3b73-4467-b009-277b12a70c63', NULL, NULL, 'Transport', '🚗', 'expense', 12, '2026-12-31 08:25:39.207597+00', NULL);
INSERT INTO public.categories VALUES ('18008d6a-6397-48e9-a58e-69b742e0d7d9', NULL, NULL, 'Dining Out', '🍽️', 'expense', 13, '2026-12-31 08:25:39.207599+00', NULL);
INSERT INTO public.categories VALUES ('cb962512-7c95-4811-bd5a-c1d0d5253ae7', NULL, NULL, 'Travel & Vacation', '✈️', 'expense', 14, '2026-12-31 08:25:39.2076+00', NULL);
INSERT INTO public.categories VALUES ('52d4c32f-a410-41a4-ad07-bd95afde2692', NULL, NULL, 'Entertainment', '🎬', 'expense', 15, '2026-12-31 08:25:39.207602+00', NULL);
INSERT INTO public.categories VALUES ('ebb70f81-c69e-411a-b60d-185341c82b07', NULL, NULL, 'Subscriptions', '📱', 'expense', 16, '2026-12-31 08:25:39.207604+00', NULL);
INSERT INTO public.categories VALUES ('4e275416-214e-4c10-858b-e50503739085', NULL, NULL, 'Sports & Fitness', '🏋️', 'expense', 17, '2026-12-31 08:25:39.207606+00', NULL);
INSERT INTO public.categories VALUES ('6a5d9961-5012-4fd5-978e-e4788a890cf0', NULL, NULL, 'Healthcare', '🏥', 'expense', 18, '2026-12-31 08:25:39.207607+00', NULL);
INSERT INTO public.categories VALUES ('3494bf5c-c4f8-4a71-ad8b-f06f4e9c27d5', NULL, NULL, 'Insurance', '🛡️', 'expense', 19, '2026-12-31 08:25:39.207609+00', NULL);
INSERT INTO public.categories VALUES ('7514535d-05b0-434c-861b-e60f75018c74', NULL, NULL, 'Utilities', '⚡', 'expense', 20, '2026-12-31 08:25:39.20761+00', NULL);
INSERT INTO public.categories VALUES ('8dbc38c6-c0ea-4068-b36d-870198f56494', NULL, NULL, 'Shopping', '🛍️', 'expense', 21, '2026-12-31 08:25:39.207612+00', NULL);
INSERT INTO public.categories VALUES ('53e5d0d1-fe82-4411-903c-9616c1f08937', NULL, NULL, 'Education', '📚', 'expense', 22, '2026-12-31 08:25:39.207614+00', NULL);
INSERT INTO public.categories VALUES ('37c2a213-7c67-4e3b-814a-d2d629dcf15c', NULL, NULL, 'Gifts & Donations', '🎁', 'expense', 23, '2026-12-31 08:25:39.207616+00', NULL);
INSERT INTO public.categories VALUES ('e949239d-0e78-4fef-8ca2-83020876c09f', NULL, NULL, 'Taxes & Fees', '🧾', 'expense', 24, '2026-12-31 08:25:39.207617+00', NULL);
INSERT INTO public.categories VALUES ('e3567c68-3f7d-4c9a-afce-0903102d61a1', NULL, NULL, 'Cash', '💶', 'expense', 25, '2026-12-31 08:25:39.207619+00', NULL);
INSERT INTO public.categories VALUES ('61831f35-2254-4a48-ac56-4d345377b018', NULL, NULL, 'Other Expense', '❓', 'expense', 99, '2026-12-31 08:25:39.20762+00', NULL);
INSERT INTO public.categories VALUES ('78c8d1ea-1315-4782-8bad-f6a87d8a0da5', NULL, NULL, 'Depot Transfer', '🏦', 'transfer', 30, '2026-12-31 08:25:39.207622+00', NULL);
INSERT INTO public.categories VALUES ('c865d2df-7d8d-4e80-9141-d5c4b4b1b8f7', NULL, NULL, 'Savings & Investments', '📈', 'transfer', 31, '2026-12-31 08:25:39.207624+00', NULL);
INSERT INTO public.categories VALUES ('ef99fee0-52ac-47bf-90c8-bbb49c794c30', NULL, NULL, 'Internal Transfer', '🔄', 'transfer', 32, '2026-12-31 08:25:39.207625+00', NULL);
INSERT INTO public.classification_rules VALUES ('bae5321a-d16b-46f3-9876-aaf7e5f7275b', '00000000-0000-4000-8000-0000000a11a0', '18008d6a-6397-48e9-a58e-69b742e0d7d9', 'any', 'contains', 'Kiosk am Park', 50, true, '2026-12-31 08:25:45.397163+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('93805089-f4cd-4806-a51a-bbd9e26cb2ab', NULL, 'Savings Rate', 'Percentage of income saved (not spent)', 'pct(net_cashflow, total_income)', '%', 'monthly', NULL, true, '2026-12-31 08:25:39.212357+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('2f498897-bec1-467c-af88-0288634b9513', NULL, 'Expense Ratio', 'Percentage of income spent', 'pct(total_expense, total_income)', '%', 'monthly', NULL, true, '2026-12-31 08:25:39.212363+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('461707fa-454a-42ca-a61d-4d9c15de5567', NULL, 'Daily Burn Rate', 'Average daily spending', 'total_expense / days_in_period', '€', 'monthly', NULL, true, '2026-12-31 08:25:39.212365+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('844db6ab-b00b-45a8-ac65-6247adfa5180', NULL, 'Groceries Share', 'Groceries as percentage of total expenses', 'pct(category_groceries_total, total_expense)', '%', 'monthly', NULL, true, '2026-12-31 08:25:39.212367+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('46e67126-3388-49f3-9223-2fa0bad3e8df', NULL, 'Dining Out Share', 'Dining out as percentage of total expenses', 'pct(category_dining_out_total, total_expense)', '%', 'monthly', NULL, true, '2026-12-31 08:25:39.212369+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('79b35eec-53ec-4530-9a21-af2585c785fe', NULL, 'Subscriptions Share', 'Recurring subscriptions as percentage of total expenses', 'pct(category_subscriptions_total, total_expense)', '%', 'monthly', NULL, true, '2026-12-31 08:25:39.21237+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('7f168143-44b2-4d52-ad6f-0bbbafb90dbc', NULL, 'MoM Expense Change', 'Month-over-month percentage change in total expenses', 'change(total_expense, prev_total_expense)', '%', 'monthly', NULL, true, '2026-12-31 08:25:39.212372+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('2b738ab1-ad22-4ffd-b02b-656d63dda518', NULL, 'MoM Income Change', 'Month-over-month percentage change in total income', 'change(total_income, prev_total_income)', '%', 'monthly', NULL, true, '2026-12-31 08:25:39.212374+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('4e127de7-30ba-4e14-a724-a6ec821ee091', NULL, 'Largest Expense Ratio', 'Largest single expense as percentage of total expenses', 'pct(max_expense, total_expense)', '%', 'monthly', NULL, true, '2026-12-31 08:25:39.212375+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('9c05cd44-e451-415e-89ea-95f8f751878a', NULL, 'Average Transaction Size', 'Average expense per transaction', 'avg_expense', '€', 'monthly', NULL, true, '2026-12-31 08:25:39.212377+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('4644e69f-8fc1-427d-8c6c-37a1aa9ddbd0', '00000000-0000-4000-8000-0000000a11a0', 'Left after rent', 'Custom user-defined KPI', 'total_income - category_rent_and_housing_total', '%', 'monthly', '{"vars": ["category_rent_and_housing_total", "total_income"]}', true, '2026-12-31 08:25:46.808944+00', NULL);
INSERT INTO public.kpi_snapshots VALUES ('5ded6234-453e-4a7d-9061-74e753081af7', '46e67126-3388-49f3-9223-2fa0bad3e8df', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 1.9457, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('6c705963-20cd-43c6-bcd1-49d59f20b618', '79b35eec-53ec-4530-9a21-af2585c785fe', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 0.0000, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('fa5c5e02-22a9-4f1a-8d72-3ef09d62761b', '844db6ab-b00b-45a8-ac65-6247adfa5180', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 6.9796, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('fbd9ee05-fa7b-4283-b6c5-767b32bd8977', '9c05cd44-e451-415e-89ea-95f8f751878a', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 402.6000, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('713d72be-6532-4c83-a184-e8fa1286c69c', '461707fa-454a-42ca-a61d-4d9c15de5567', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 38.9613, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('7fa24b14-a4e7-4ab5-a8b5-b73159237663', '7f168143-44b2-4d52-ad6f-0bbbafb90dbc', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 1873.5294, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('99ff04c4-4c27-42af-91d1-6e457d8b8e4b', '4e127de7-30ba-4e14-a724-a6ec821ee091', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 91.0747, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('9bafc0d9-48bb-4ba4-8a1f-09f93165d64b', '93805089-f4cd-4806-a51a-bbd9e26cb2ab', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 0.0000, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('6c666a67-7b79-4ec5-bf5c-df6b28e7e573', '4644e69f-8fc1-427d-8c6c-37a1aa9ddbd0', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', -1100.0000, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('a712605a-feab-4d18-914e-16eea7a3032a', '2b738ab1-ad22-4ffd-b02b-656d63dda518', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 0.0000, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.kpi_snapshots VALUES ('eb3de53b-45ec-4c81-93c5-13afc9db7b4c', '2f498897-bec1-467c-af88-0288634b9513', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 0.0000, '{"tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "net_cashflow": -1207.8, "total_income": 0.0, "total_expense": 1207.8, "days_in_period": 31, "prev_net_cashflow": -61.2, "prev_total_income": 0.0, "prev_total_expense": 61.2, "category_groceries_count": 1, "category_groceries_total": 84.3, "category_dining_out_count": 1, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_rent_and_housing_total": 1100.0}', '2026-12-31 08:25:49.316601+00');
INSERT INTO public.schema_migrations VALUES (1, 'init', '4883d0b46535de31112851af6bfe7854d3040413c5ecd5f25b1ecfca4be56db3', '2026-12-31 08:25:38.126932+00');
INSERT INTO public.schema_migrations VALUES (2, 'cashflow_and_kpis', '4c12f0d1b82f3a1eb35833e1168194aed00a3ad25b2a36307b4c9a6f2a99eb74', '2026-12-31 08:25:38.141494+00');
INSERT INTO public.transactions VALUES ('80322d46-a886-4705-bfd8-1d91c2c7eb94', '6a40d177-f441-493f-b4a8-5ac9255dc7d2', 'cfca399b-2f00-4dc2-8b43-ea462040a9c3', '00000000-0000-4000-8000-00000000d4b0', '2026-11-30', NULL, -61.20, 'Einkauf', 'REWE Markt', '000000', 'e66761d56c65d987d457bebf09cd5748079d51c27086f1425d3faf2f20edf1b5', false, false, '2026-12-31 08:25:42.109992+00', '2026-12-31 08:25:42.122364+00');
INSERT INTO public.transactions VALUES ('361fc69a-74d0-49d2-9011-85c0cd79ce92', '6a40d177-f441-493f-b4a8-5ac9255dc7d2', 'e2a07a43-0c87-40e5-bca6-2fe1b6c71e82', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, -1100.00, 'Miete Wohnung 4', 'Hausverwaltung Muster', '000002', '359250a0a263a24bf1cd32c881b3f18177501aa540fa0c5f548a2be6a3760fd4', false, false, '2026-12-31 08:25:42.128612+00', '2026-12-31 08:25:42.131905+00');
INSERT INTO public.transactions VALUES ('bee78e92-9381-41b5-92f9-9804155cfabf', '6a40d177-f441-493f-b4a8-5ac9255dc7d2', 'cfca399b-2f00-4dc2-8b43-ea462040a9c3', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, -84.30, 'Einkauf', 'REWE Markt', '000003', 'e552df42a1d43a0a09e4e0571068f78cdcaccc353d85a17da8237dc6d82c7169', false, false, '2026-12-31 08:25:42.132851+00', '2026-12-31 08:25:42.136378+00');
INSERT INTO public.transactions VALUES ('c41b1044-4a56-4f30-9427-f9bd1418f1c6', '9d05923e-f2c4-418f-be71-dafe4acdc7c1', 'ef99fee0-52ac-47bf-90c8-bbb49c794c30', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, 300.00, 'Sparen', 'Test Person', '000000 DE02120300000000001111', 'a932a5771e2f1e15a5a2347a86ba352a90acb81dcc039499e22e39da2a788de5', false, false, '2026-12-31 08:25:42.151596+00', '2026-12-31 08:25:42.155315+00');
INSERT INTO public.transactions VALUES ('1362542f-af43-4ff9-934a-cd668fb3af17', '6a40d177-f441-493f-b4a8-5ac9255dc7d2', 'ef99fee0-52ac-47bf-90c8-bbb49c794c30', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, -300.00, 'Sparen', 'Test Person', '000005 DE02120300000000002222', '3c27be119221b150f7881ecba1e16059a529635233ae2ac01d9fbeb51e9baf6e', false, false, '2026-12-31 08:25:42.142035+00', '2026-12-31 08:25:42.168918+00');
INSERT INTO public.transactions VALUES ('dae910ee-022f-4ed8-926b-32faa86f5e8e', '6a40d177-f441-493f-b4a8-5ac9255dc7d2', '18008d6a-6397-48e9-a58e-69b742e0d7d9', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, -23.50, 'Danke', 'Kiosk am Park', '000004', '4db1b66fdc05a422f05db3ec0a454ecf979a4f67c7a93d992df8b00cf8d965fe', true, false, '2026-12-31 08:25:42.137536+00', '2026-12-31 08:25:45.385667+00');
INSERT INTO public.transactions VALUES ('c41dea71-9648-45e1-8e5b-14a121f8c6ef', '6a40d177-f441-493f-b4a8-5ac9255dc7d2', '92206ed9-fa31-485d-a880-cfc3226708f6', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, 3200.00, 'Gehalt', 'Beispiel GmbH', '000001', '07b4a130f902d7fca7c18da3f28c8f6655cb40a1e4d71a36ab0ffdfd173c0443', false, true, '2026-12-31 08:25:42.123652+00', '2026-12-31 08:25:45.432728+00');
INSERT INTO public.users VALUES ('00000000-0000-4000-8000-0000000a11a0', NULL, 'Anna', 'Europe/Berlin', NULL, true, NULL, NULL, NULL, '', '', NULL, NULL, '2026-12-31 08:25:40.434034+00', NULL);
ALTER TABLE ONLY public.accounts
    ADD CONSTRAINT accounts_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.auth_identities
    ADD CONSTRAINT auth_identities_email_key UNIQUE (email);
ALTER TABLE ONLY public.auth_identities
    ADD CONSTRAINT auth_identities_google_sub_key UNIQUE (google_sub);
ALTER TABLE ONLY public.auth_identities
    ADD CONSTRAINT auth_identities_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.bank_connections
    ADD CONSTRAINT bank_connections_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.categories
    ADD CONSTRAINT categories_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.classification_rules
    ADD CONSTRAINT classification_rules_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.household_invites
    ADD CONSTRAINT household_invites_email_key UNIQUE (email);
ALTER TABLE ONLY public.household_invites
    ADD CONSTRAINT household_invites_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.kpi_definitions
    ADD CONSTRAINT kpi_definitions_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.kpi_snapshots
    ADD CONSTRAINT kpi_snapshots_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.monthly_reports
    ADD CONSTRAINT monthly_reports_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.projection_configs
    ADD CONSTRAINT projection_configs_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.projection_snapshots
    ADD CONSTRAINT projection_snapshots_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.schema_migrations
    ADD CONSTRAINT schema_migrations_pkey PRIMARY KEY (version);
ALTER TABLE ONLY public.sync_state
    ADD CONSTRAINT sync_state_pkey PRIMARY KEY (key);
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT transactions_import_hash_key UNIQUE (import_hash);
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT transactions_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);
ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_telegram_id_key UNIQUE (telegram_id);
CREATE INDEX ix_accounts_user_id ON public.accounts USING btree (user_id);
CREATE INDEX ix_auth_identities_user_id ON public.auth_identities USING btree (user_id);
CREATE INDEX ix_bank_connections_user_id ON public.bank_connections USING btree (user_id);
CREATE INDEX ix_categories_user_id ON public.categories USING btree (user_id);
CREATE INDEX ix_classification_rules_user_id ON public.classification_rules USING btree (user_id);
CREATE INDEX ix_household_invites_user_id ON public.household_invites USING btree (user_id);
CREATE INDEX ix_kpi_definitions_user_id ON public.kpi_definitions USING btree (user_id);
CREATE INDEX ix_kpi_snapshots_kpi_id ON public.kpi_snapshots USING btree (kpi_id);
CREATE INDEX ix_kpi_snapshots_user_id ON public.kpi_snapshots USING btree (user_id);
CREATE INDEX ix_monthly_reports_user_id ON public.monthly_reports USING btree (user_id);
CREATE INDEX ix_projection_configs_user_id ON public.projection_configs USING btree (user_id);
CREATE INDEX ix_projection_snapshots_projection_id ON public.projection_snapshots USING btree (projection_id);
CREATE INDEX ix_projection_snapshots_user_id ON public.projection_snapshots USING btree (user_id);
CREATE INDEX ix_transactions_account_date ON public.transactions USING btree (account_id, transaction_date);
CREATE INDEX ix_transactions_category ON public.transactions USING btree (category_id);
CREATE OR REPLACE VIEW public.account_balances AS
 SELECT a.id,
    a.user_id,
    a.name,
    a.iban,
    a.currency,
    a.include_in_household,
    a.is_depot,
    a.is_active,
    a.initial_balance,
    ((a.initial_balance + COALESCE(sum(t.amount), (0)::numeric)))::numeric(14,2) AS balance,
    (count(t.id))::integer AS transaction_count,
    max(t.transaction_date) AS last_transaction_date
   FROM (public.accounts a
     LEFT JOIN public.transactions t ON (((t.account_id)::text = (a.id)::text)))
  WHERE a.is_active
  GROUP BY a.id;
ALTER TABLE ONLY public.accounts
    ADD CONSTRAINT accounts_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.auth_identities
    ADD CONSTRAINT auth_identities_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.bank_connections
    ADD CONSTRAINT bank_connections_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.categories
    ADD CONSTRAINT categories_parent_id_fkey FOREIGN KEY (parent_id) REFERENCES public.categories(id) ON DELETE SET NULL;
ALTER TABLE ONLY public.categories
    ADD CONSTRAINT categories_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.classification_rules
    ADD CONSTRAINT classification_rules_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.categories(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.classification_rules
    ADD CONSTRAINT classification_rules_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.household_invites
    ADD CONSTRAINT household_invites_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.kpi_definitions
    ADD CONSTRAINT kpi_definitions_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.kpi_snapshots
    ADD CONSTRAINT kpi_snapshots_kpi_id_fkey FOREIGN KEY (kpi_id) REFERENCES public.kpi_definitions(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.kpi_snapshots
    ADD CONSTRAINT kpi_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.monthly_reports
    ADD CONSTRAINT monthly_reports_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.projection_configs
    ADD CONSTRAINT projection_configs_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.projection_snapshots
    ADD CONSTRAINT projection_snapshots_projection_id_fkey FOREIGN KEY (projection_id) REFERENCES public.projection_configs(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.projection_snapshots
    ADD CONSTRAINT projection_snapshots_user_id_fkey FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT transactions_account_id_fkey FOREIGN KEY (account_id) REFERENCES public.accounts(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT transactions_bank_connection_id_fkey FOREIGN KEY (bank_connection_id) REFERENCES public.bank_connections(id) ON DELETE SET NULL;
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT transactions_category_id_fkey FOREIGN KEY (category_id) REFERENCES public.categories(id) ON DELETE SET NULL;
