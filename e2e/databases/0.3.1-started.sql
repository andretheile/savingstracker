SELECT pg_catalog.set_config('search_path', '', false);
CREATE TABLE public.accounts (
    user_id character varying(36) NOT NULL,
    name character varying(255) NOT NULL,
    iban character varying(34),
    currency character varying(3) NOT NULL,
    initial_balance numeric(12,2) NOT NULL,
    is_active boolean NOT NULL,
    include_in_household boolean NOT NULL,
    is_depot boolean NOT NULL,
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.auth_identities (
    user_id character varying(36) NOT NULL,
    email character varying(255) NOT NULL,
    google_sub character varying(255),
    name character varying(255) NOT NULL,
    picture character varying(1024),
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.bank_connections (
    user_id character varying(36) NOT NULL,
    bank_blz character varying(16) NOT NULL,
    bank_name character varying(255) NOT NULL,
    fints_url character varying(512) NOT NULL,
    login_name character varying(512) NOT NULL,
    pin_encrypted text,
    adapter_type character varying(32) NOT NULL,
    last_synced_at timestamp with time zone,
    sync_status character varying(32) NOT NULL,
    last_error text,
    is_active boolean NOT NULL,
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.categories (
    user_id character varying(36),
    parent_id character varying(36),
    name character varying(128) NOT NULL,
    icon character varying(8) NOT NULL,
    direction character varying(16) NOT NULL,
    sort_order integer NOT NULL,
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.classification_rules (
    user_id character varying(36) NOT NULL,
    category_id character varying(36) NOT NULL,
    field character varying(32) NOT NULL,
    operator character varying(16) NOT NULL,
    value character varying(512) NOT NULL,
    priority integer NOT NULL,
    is_active boolean NOT NULL,
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.household_invites (
    user_id character varying(36) NOT NULL,
    email character varying(255) NOT NULL,
    invited_by_email character varying(255) NOT NULL,
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.kpi_definitions (
    user_id character varying(36),
    name character varying(128) NOT NULL,
    description text NOT NULL,
    formula text NOT NULL,
    unit character varying(16) NOT NULL,
    period character varying(16) NOT NULL,
    required_variables json,
    is_active boolean NOT NULL,
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.kpi_snapshots (
    kpi_id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    period_start date NOT NULL,
    period_end date NOT NULL,
    value numeric(14,4) NOT NULL,
    variable_values json,
    computed_at timestamp with time zone NOT NULL,
    id character varying(36) NOT NULL
);
CREATE TABLE public.monthly_reports (
    user_id character varying(36) NOT NULL,
    report_month date NOT NULL,
    report_data json NOT NULL,
    sent_via_telegram boolean NOT NULL,
    sent_at timestamp with time zone,
    computed_at timestamp with time zone NOT NULL,
    id character varying(36) NOT NULL
);
CREATE TABLE public.projection_configs (
    user_id character varying(36) NOT NULL,
    name character varying(128) NOT NULL,
    annual_return_pct numeric(5,2) NOT NULL,
    inflation_pct numeric(5,2) NOT NULL,
    horizon_years integer NOT NULL,
    monthly_contribution numeric(12,2),
    use_actual_savings boolean NOT NULL,
    is_active boolean NOT NULL,
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.projection_snapshots (
    projection_id character varying(36) NOT NULL,
    user_id character varying(36) NOT NULL,
    computed_for_month date NOT NULL,
    current_savings_rate numeric(6,2) NOT NULL,
    monthly_contribution numeric(12,2) NOT NULL,
    projected_value_nominal numeric(14,2) NOT NULL,
    projected_value_real numeric(14,2) NOT NULL,
    scenarios json,
    computed_at timestamp with time zone NOT NULL,
    id character varying(36) NOT NULL
);
CREATE TABLE public.transactions (
    account_id character varying(36) NOT NULL,
    category_id character varying(36),
    bank_connection_id character varying(36),
    transaction_date date NOT NULL,
    value_date date,
    amount numeric(12,2) NOT NULL,
    description text NOT NULL,
    counterparty character varying(512) NOT NULL,
    reference character varying(512) NOT NULL,
    import_hash character varying(64),
    is_manually_classified boolean NOT NULL,
    exclude_from_totals boolean NOT NULL,
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
CREATE TABLE public.users (
    telegram_id bigint,
    name character varying(255) NOT NULL,
    timezone character varying(64) NOT NULL,
    preferences json,
    is_active boolean NOT NULL,
    telegram_bot_token_encrypted text,
    telegram_bot_username character varying(255),
    telegram_bot_name character varying(255),
    telegram_allowed_user_ids character varying(512) NOT NULL,
    telegram_allowed_chat_ids character varying(512) NOT NULL,
    openrouter_api_key_encrypted text,
    openrouter_model character varying(128),
    id character varying(36) NOT NULL,
    created_at timestamp with time zone NOT NULL,
    updated_at timestamp with time zone
);
INSERT INTO public.accounts VALUES ('00000000-0000-4000-8000-0000000a11a0', 'DKB (1111)', 'DE02120300000000001111', 'EUR', 211.50, true, true, false, '6c759872-dadc-4302-b16c-70925d4453e2', '2026-12-31 08:25:05.792746+00', '2026-12-31 08:25:05.840074+00');
INSERT INTO public.accounts VALUES ('00000000-0000-4000-8000-0000000a11a0', 'DKB (2222)', 'DE02120300000000002222', 'EUR', 5000.00, true, false, false, '6374a462-31de-4dd4-a024-9cbc5b70585c', '2026-12-31 08:25:05.842001+00', '2026-12-31 08:25:12.095419+00');
INSERT INTO public.auth_identities VALUES ('00000000-0000-4000-8000-0000000a11a0', 'anna@example.com', 'anna@example.com', 'Anna', NULL, 'f7d8b0db-8038-4fb4-9c4c-ec09c0b1a5b1', '2026-12-31 08:25:04.088063+00', NULL);
INSERT INTO public.bank_connections VALUES ('00000000-0000-4000-8000-0000000a11a0', '12030000', 'DKB', 'https://fints.dkb.de/fints', 'gAAAAABrNhFhd3lCdFabhswco12AbPVz2yspu1aUqcqJ_pKmp5c8lALI7vqS0XXEmmTGu5GhtT4iLva7TpRB6l6U63dXceLVay7bv9XWYN7M2_AydYHYOUQ=', 'gAAAAABrNhFh2Ges0d7JjdSF4m-AhOplXEi8ZsZHjCqnTsDjcl0TTMwser-FWyWaR0GJufJXCm4l-oydCSEoqyhbTuFIEVsVlw==', 'fints', NULL, 'idle', NULL, true, '00000000-0000-4000-8000-00000000d4b0', '2026-12-31 08:25:05.289571+00', '2026-12-31 08:25:05.785489+00');
INSERT INTO public.categories VALUES (NULL, NULL, 'Salary', '💰', 'income', 1, '46ebb3d3-fb3f-4fe8-87c0-fbab4d7ebeab', '2026-12-31 08:25:02.57875+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Freelance', '💼', 'income', 2, '99742969-c0fe-48af-be22-7591b6baae8a', '2026-12-31 08:25:02.578757+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Other Income', '💵', 'income', 3, '69757e27-6593-44b7-9f9f-078e5428e1b5', '2026-12-31 08:25:02.578759+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Rent & Housing', '🏠', 'expense', 10, '24c2e4a5-ea9d-40fa-8cba-65d4a737bef5', '2026-12-31 08:25:02.578761+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Groceries', '🛒', 'expense', 11, '3f70db9a-154b-45ae-999a-64aab8319f8d', '2026-12-31 08:25:02.578763+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Transport', '🚗', 'expense', 12, '80f7ea58-9779-4d71-9bd5-071fec58fb32', '2026-12-31 08:25:02.578765+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Dining Out', '🍽️', 'expense', 13, 'dfd82d6c-a584-4505-8e02-b48321590e45', '2026-12-31 08:25:02.578767+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Travel & Vacation', '✈️', 'expense', 14, 'b4c94d2d-20ee-443a-af2c-0ab7e2bdeb13', '2026-12-31 08:25:02.578768+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Entertainment', '🎬', 'expense', 15, 'ad1dab67-957b-4f55-89d8-4bae96765d0a', '2026-12-31 08:25:02.57877+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Subscriptions', '📱', 'expense', 16, '0172e418-420a-4567-ad2a-1156d94f2ae3', '2026-12-31 08:25:02.578772+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Sports & Fitness', '🏋️', 'expense', 17, '5ef9ab07-013b-49a1-9c21-9a588623f881', '2026-12-31 08:25:02.578773+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Healthcare', '🏥', 'expense', 18, 'c8dd83d2-62e4-49fa-a789-a673670f2cc3', '2026-12-31 08:25:02.578775+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Insurance', '🛡️', 'expense', 19, '900d0112-1b58-4ae2-859b-d6ae87d39d8d', '2026-12-31 08:25:02.578777+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Utilities', '⚡', 'expense', 20, 'abb8d286-56e6-41e0-a116-25c63f0b45f2', '2026-12-31 08:25:02.578778+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Shopping', '🛍️', 'expense', 21, '2b41c649-780f-45d0-b984-a6d4876f69e9', '2026-12-31 08:25:02.57878+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Education', '📚', 'expense', 22, 'a92fdf57-de8d-4e09-9cf7-c655b7396817', '2026-12-31 08:25:02.578782+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Gifts & Donations', '🎁', 'expense', 23, '16e187ad-0e7e-4549-a3f5-23f9ced78000', '2026-12-31 08:25:02.578783+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Taxes & Fees', '🧾', 'expense', 24, 'f2f16724-7a17-4110-9302-bf5321361fb8', '2026-12-31 08:25:02.578785+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Cash', '💶', 'expense', 25, '93a62d7e-54a9-4379-a57c-fc126e5a86cd', '2026-12-31 08:25:02.578786+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Other Expense', '❓', 'expense', 99, '58ead4d1-42a3-4b06-895a-8b8d0bb7fadc', '2026-12-31 08:25:02.578788+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Depot Transfer', '🏦', 'transfer', 30, 'faa8f03c-d58f-44f3-bb07-fdd471a5cf04', '2026-12-31 08:25:02.578789+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Savings & Investments', '📈', 'transfer', 31, '0ac574ee-d7fb-41d9-ae21-b3dcf5e3a779', '2026-12-31 08:25:02.578791+00', NULL);
INSERT INTO public.categories VALUES (NULL, NULL, 'Internal Transfer', '🔄', 'transfer', 32, 'c6ac7201-a7bc-477f-a6ab-e88119ea199a', '2026-12-31 08:25:02.578792+00', NULL);
INSERT INTO public.classification_rules VALUES ('00000000-0000-4000-8000-0000000a11a0', 'dfd82d6c-a584-4505-8e02-b48321590e45', 'any', 'contains', 'Kiosk am Park', 50, true, 'd98e0437-d53f-48fa-83ae-82c9c2f3d7fe', '2026-12-31 08:25:09.035929+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'Savings Rate', 'Percentage of income saved (not spent)', 'pct(net_cashflow, total_income)', '%', 'monthly', NULL, true, 'e2093fa4-8589-43cb-99d7-87759eeedb6b', '2026-12-31 08:25:02.583833+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'Expense Ratio', 'Percentage of income spent', 'pct(total_expense, total_income)', '%', 'monthly', NULL, true, '75a31da2-b279-4108-a5a5-7db33af3953b', '2026-12-31 08:25:02.583838+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'Daily Burn Rate', 'Average daily spending', 'total_expense / days_in_period', '€', 'monthly', NULL, true, 'b560e3b5-12f2-42fa-a3bc-69ff39ec7175', '2026-12-31 08:25:02.58384+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'Groceries Share', 'Groceries as percentage of total expenses', 'pct(category_groceries_total, total_expense)', '%', 'monthly', NULL, true, 'b5374716-9d49-4fd5-a89a-9957d2c8611e', '2026-12-31 08:25:02.583842+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'Dining Out Share', 'Dining out as percentage of total expenses', 'pct(category_dining_out_total, total_expense)', '%', 'monthly', NULL, true, 'd74c7f99-85cd-4a8a-93fc-390f2980cd3b', '2026-12-31 08:25:02.583844+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'Subscriptions Share', 'Recurring subscriptions as percentage of total expenses', 'pct(category_subscriptions_total, total_expense)', '%', 'monthly', NULL, true, '57967903-ff97-4290-9eb3-6e1f13130c1b', '2026-12-31 08:25:02.583846+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'MoM Expense Change', 'Month-over-month percentage change in total expenses', 'change(total_expense, prev_total_expense)', '%', 'monthly', NULL, true, 'd66903ba-b5ab-4ba7-bd19-54d7d8b7da75', '2026-12-31 08:25:02.583847+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'MoM Income Change', 'Month-over-month percentage change in total income', 'change(total_income, prev_total_income)', '%', 'monthly', NULL, true, '2db96442-2ae7-48df-af30-f814e9472b37', '2026-12-31 08:25:02.583849+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'Largest Expense Ratio', 'Largest single expense as percentage of total expenses', 'pct(max_expense, total_expense)', '%', 'monthly', NULL, true, '3833ddb3-adfd-4ee7-ae7d-b03ecede7a2e', '2026-12-31 08:25:02.583851+00', NULL);
INSERT INTO public.kpi_definitions VALUES (NULL, 'Average Transaction Size', 'Average expense per transaction', 'avg_expense', '€', 'monthly', NULL, true, '532110ad-aa44-4694-a03c-4391f9f4b056', '2026-12-31 08:25:02.583852+00', NULL);
INSERT INTO public.kpi_definitions VALUES ('00000000-0000-4000-8000-0000000a11a0', 'Left after rent', 'Custom user-defined KPI', 'total_income - category_rent_and_housing_total', '%', 'monthly', '{"vars": ["category_rent_and_housing_total", "total_income"]}', true, '4c4fa10d-5c86-4352-80cd-302eee638a5a', '2026-12-31 08:25:10.445382+00', NULL);
INSERT INTO public.kpi_snapshots VALUES ('b5374716-9d49-4fd5-a89a-9957d2c8611e', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 6.9796, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', '12ec1222-b135-4ed5-9f57-f44cc71e6225');
INSERT INTO public.kpi_snapshots VALUES ('d66903ba-b5ab-4ba7-bd19-54d7d8b7da75', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 1873.5294, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', '31570a1b-9f73-40e6-9d9c-6d5943c14bcb');
INSERT INTO public.kpi_snapshots VALUES ('3833ddb3-adfd-4ee7-ae7d-b03ecede7a2e', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 91.0747, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', '40899ea4-6704-4061-bc8e-ae1d09a862c3');
INSERT INTO public.kpi_snapshots VALUES ('75a31da2-b279-4108-a5a5-7db33af3953b', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 0.0000, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', '6cd5ed68-37bb-49d1-a23c-58cea9798a3f');
INSERT INTO public.kpi_snapshots VALUES ('4c4fa10d-5c86-4352-80cd-302eee638a5a', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', -1100.0000, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', 'd7ebfea5-4645-4e43-bec2-32eae0d697fd');
INSERT INTO public.kpi_snapshots VALUES ('2db96442-2ae7-48df-af30-f814e9472b37', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 0.0000, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', '7858486d-604d-4094-bb5e-91be346f95ea');
INSERT INTO public.kpi_snapshots VALUES ('532110ad-aa44-4694-a03c-4391f9f4b056', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 402.6000, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', '864e1d2c-5da5-486e-9d18-823b102e1acc');
INSERT INTO public.kpi_snapshots VALUES ('b560e3b5-12f2-42fa-a3bc-69ff39ec7175', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 38.9613, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', 'b3b5d478-3819-49e0-b7e2-05dab63ecf6d');
INSERT INTO public.kpi_snapshots VALUES ('e2093fa4-8589-43cb-99d7-87759eeedb6b', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 0.0000, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', 'c6346397-b6d8-4c9a-b341-c4d2235797e0');
INSERT INTO public.kpi_snapshots VALUES ('d74c7f99-85cd-4a8a-93fc-390f2980cd3b', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 1.9457, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', 'c658f1e3-0aca-48a2-a71b-4cd9d16648b4');
INSERT INTO public.kpi_snapshots VALUES ('57967903-ff97-4290-9eb3-6e1f13130c1b', '00000000-0000-4000-8000-0000000a11a0', '2026-12-01', '2026-12-31', 0.0000, '{"total_income": 0.0, "total_expense": 1207.8, "net_cashflow": -1207.8, "tx_count": 3, "avg_expense": 402.59999999999997, "max_expense": 1100.0, "days_in_period": 31, "prev_total_income": 0.0, "prev_total_expense": 61.2, "prev_net_cashflow": -61.2, "category_rent_and_housing_total": 1100.0, "category_groceries_total": 84.3, "category_dining_out_total": 23.5, "category_rent_and_housing_count": 1, "category_groceries_count": 1, "category_dining_out_count": 1}', '2026-12-31 08:25:12.970829+00', 'f48d877e-bb6b-4aed-b74c-808ac9c344d9');
INSERT INTO public.transactions VALUES ('6c759872-dadc-4302-b16c-70925d4453e2', '3f70db9a-154b-45ae-999a-64aab8319f8d', '00000000-0000-4000-8000-00000000d4b0', '2026-11-30', NULL, -61.20, 'Einkauf', 'REWE Markt', '000000', '5101b240c0e356f334537e37f94ee558ec674ba6ae00efe4751d7a59efbbf804', false, false, 'cbd774c7-3d33-4997-921b-751034cbd86f', '2026-12-31 08:25:05.79895+00', '2026-12-31 08:25:05.811477+00');
INSERT INTO public.transactions VALUES ('6c759872-dadc-4302-b16c-70925d4453e2', '24c2e4a5-ea9d-40fa-8cba-65d4a737bef5', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, -1100.00, 'Miete Wohnung 4', 'Hausverwaltung Muster', '000002', '80d2aae0fc0e8f6806f84ac41c7add73581cea24574165c12b4d2921bbc3bafd', false, false, '467274ae-1efe-49b4-b8bd-fcaeb45bf96a', '2026-12-31 08:25:05.818879+00', '2026-12-31 08:25:05.823201+00');
INSERT INTO public.transactions VALUES ('6c759872-dadc-4302-b16c-70925d4453e2', '3f70db9a-154b-45ae-999a-64aab8319f8d', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, -84.30, 'Einkauf', 'REWE Markt', '000003', '24ce77eb4611f1388d9b552febd28579adc2b75c4a2f9f3b03fb19ad1dfdd5cc', false, false, 'f75aa2c0-cf19-440b-9ac5-85cdb9477bd0', '2026-12-31 08:25:05.824232+00', '2026-12-31 08:25:05.827915+00');
INSERT INTO public.transactions VALUES ('6374a462-31de-4dd4-a024-9cbc5b70585c', 'c6ac7201-a7bc-477f-a6ab-e88119ea199a', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, 300.00, 'Sparen', 'Test Person', '000000 DE02120300000000001111', '15be3652d51a72841b3cf7a2a141852a6355bd6816bda90264b7da23af16cf79', false, false, '701a160b-57cf-41b7-ba33-4ee75a7b422c', '2026-12-31 08:25:05.843789+00', '2026-12-31 08:25:05.84957+00');
INSERT INTO public.transactions VALUES ('6c759872-dadc-4302-b16c-70925d4453e2', 'c6ac7201-a7bc-477f-a6ab-e88119ea199a', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, -300.00, 'Sparen', 'Test Person', '000005 DE02120300000000002222', '2e800b9906a860f7cb84f2a381b06b68d28aea55d30be59173b9a7325ef110bf', false, false, '075c67d6-de0c-4298-8a23-ebf35af042aa', '2026-12-31 08:25:05.833847+00', '2026-12-31 08:25:05.862825+00');
INSERT INTO public.transactions VALUES ('6c759872-dadc-4302-b16c-70925d4453e2', 'dfd82d6c-a584-4505-8e02-b48321590e45', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, -23.50, 'Danke', 'Kiosk am Park', '000004', 'ba576084c0ca6e7caa668e34cabadc26b4e51c00498105ce96bd18f47023a2a7', true, false, '873cd609-f73e-4a98-b09b-68b7a2fea179', '2026-12-31 08:25:05.828985+00', '2026-12-31 08:25:09.024774+00');
INSERT INTO public.transactions VALUES ('6c759872-dadc-4302-b16c-70925d4453e2', '46ebb3d3-fb3f-4fe8-87c0-fbab4d7ebeab', '00000000-0000-4000-8000-00000000d4b0', '2026-12-31', NULL, 3200.00, 'Gehalt', 'Beispiel GmbH', '000001', 'd0b5e49aacc00651013a65c37382fba17164d4346a581c739e4a10273354a78c', false, true, 'b8e262a7-5c83-4211-bd24-969412cb3640', '2026-12-31 08:25:05.813187+00', '2026-12-31 08:25:09.068071+00');
INSERT INTO public.users VALUES (NULL, 'Anna', 'Europe/Berlin', NULL, true, NULL, NULL, NULL, '', '', NULL, NULL, '00000000-0000-4000-8000-0000000a11a0', '2026-12-31 08:25:04.086593+00', NULL);
ALTER TABLE ONLY public.accounts
    ADD CONSTRAINT pk_accounts PRIMARY KEY (id);
ALTER TABLE ONLY public.auth_identities
    ADD CONSTRAINT pk_auth_identities PRIMARY KEY (id);
ALTER TABLE ONLY public.bank_connections
    ADD CONSTRAINT pk_bank_connections PRIMARY KEY (id);
ALTER TABLE ONLY public.categories
    ADD CONSTRAINT pk_categories PRIMARY KEY (id);
ALTER TABLE ONLY public.classification_rules
    ADD CONSTRAINT pk_classification_rules PRIMARY KEY (id);
ALTER TABLE ONLY public.household_invites
    ADD CONSTRAINT pk_household_invites PRIMARY KEY (id);
ALTER TABLE ONLY public.kpi_definitions
    ADD CONSTRAINT pk_kpi_definitions PRIMARY KEY (id);
ALTER TABLE ONLY public.kpi_snapshots
    ADD CONSTRAINT pk_kpi_snapshots PRIMARY KEY (id);
ALTER TABLE ONLY public.monthly_reports
    ADD CONSTRAINT pk_monthly_reports PRIMARY KEY (id);
ALTER TABLE ONLY public.projection_configs
    ADD CONSTRAINT pk_projection_configs PRIMARY KEY (id);
ALTER TABLE ONLY public.projection_snapshots
    ADD CONSTRAINT pk_projection_snapshots PRIMARY KEY (id);
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT pk_transactions PRIMARY KEY (id);
ALTER TABLE ONLY public.users
    ADD CONSTRAINT pk_users PRIMARY KEY (id);
ALTER TABLE ONLY public.auth_identities
    ADD CONSTRAINT uq_auth_identities_google_sub UNIQUE (google_sub);
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT uq_transactions_import_hash UNIQUE (import_hash);
CREATE INDEX ix_accounts_user_id ON public.accounts USING btree (user_id);
CREATE UNIQUE INDEX ix_auth_identities_email ON public.auth_identities USING btree (email);
CREATE INDEX ix_auth_identities_user_id ON public.auth_identities USING btree (user_id);
CREATE INDEX ix_bank_connections_user_id ON public.bank_connections USING btree (user_id);
CREATE INDEX ix_categories_user_id ON public.categories USING btree (user_id);
CREATE INDEX ix_classification_rules_user_id ON public.classification_rules USING btree (user_id);
CREATE UNIQUE INDEX ix_household_invites_email ON public.household_invites USING btree (email);
CREATE INDEX ix_household_invites_user_id ON public.household_invites USING btree (user_id);
CREATE INDEX ix_kpi_definitions_user_id ON public.kpi_definitions USING btree (user_id);
CREATE INDEX ix_kpi_snapshots_kpi_id ON public.kpi_snapshots USING btree (kpi_id);
CREATE INDEX ix_kpi_snapshots_user_id ON public.kpi_snapshots USING btree (user_id);
CREATE INDEX ix_monthly_reports_user_id ON public.monthly_reports USING btree (user_id);
CREATE INDEX ix_projection_configs_user_id ON public.projection_configs USING btree (user_id);
CREATE INDEX ix_projection_snapshots_projection_id ON public.projection_snapshots USING btree (projection_id);
CREATE INDEX ix_projection_snapshots_user_id ON public.projection_snapshots USING btree (user_id);
CREATE INDEX ix_transactions_account_date ON public.transactions USING btree (account_id, transaction_date);
CREATE INDEX ix_transactions_account_id ON public.transactions USING btree (account_id);
CREATE INDEX ix_transactions_category ON public.transactions USING btree (category_id);
CREATE UNIQUE INDEX ix_users_telegram_id ON public.users USING btree (telegram_id);
ALTER TABLE ONLY public.accounts
    ADD CONSTRAINT fk_accounts_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.auth_identities
    ADD CONSTRAINT fk_auth_identities_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.bank_connections
    ADD CONSTRAINT fk_bank_connections_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.categories
    ADD CONSTRAINT fk_categories_parent_id_categories FOREIGN KEY (parent_id) REFERENCES public.categories(id) ON DELETE SET NULL;
ALTER TABLE ONLY public.categories
    ADD CONSTRAINT fk_categories_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.classification_rules
    ADD CONSTRAINT fk_classification_rules_category_id_categories FOREIGN KEY (category_id) REFERENCES public.categories(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.classification_rules
    ADD CONSTRAINT fk_classification_rules_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.household_invites
    ADD CONSTRAINT fk_household_invites_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.kpi_definitions
    ADD CONSTRAINT fk_kpi_definitions_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.kpi_snapshots
    ADD CONSTRAINT fk_kpi_snapshots_kpi_id_kpi_definitions FOREIGN KEY (kpi_id) REFERENCES public.kpi_definitions(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.kpi_snapshots
    ADD CONSTRAINT fk_kpi_snapshots_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.monthly_reports
    ADD CONSTRAINT fk_monthly_reports_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.projection_configs
    ADD CONSTRAINT fk_projection_configs_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.projection_snapshots
    ADD CONSTRAINT fk_projection_snapshots_projection_id_projection_configs FOREIGN KEY (projection_id) REFERENCES public.projection_configs(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.projection_snapshots
    ADD CONSTRAINT fk_projection_snapshots_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT fk_transactions_account_id_accounts FOREIGN KEY (account_id) REFERENCES public.accounts(id) ON DELETE CASCADE;
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT fk_transactions_bank_connection_id_bank_connections FOREIGN KEY (bank_connection_id) REFERENCES public.bank_connections(id) ON DELETE SET NULL;
ALTER TABLE ONLY public.transactions
    ADD CONSTRAINT fk_transactions_category_id_categories FOREIGN KEY (category_id) REFERENCES public.categories(id) ON DELETE SET NULL;
