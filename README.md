# SavingsTracker

Self-hosted household finance app: Google login, a React dashboard, FinTS bank sync (DKB and other German banks), rule-based classification, custom KPI formulas, savings projections, and an optional Telegram bot with OpenRouter chat.

Live production is typically served at `https://savings.tradercouncil.app` behind Traefik.

---

## What it does

- **Web dashboard** — Overview, chat, projections, KPIs, banking, transactions, settings. Sign in with Google. A household is one shared `users` row; invite extra emails from Settings instead of creating a second dashboard.
- **Bank sync** — Link one or more banks in Banking: ~35 FinTS banks are built in (DKB, ING, comdirect, Sparkassen, Volksbanken, …), any other FinTS bank works with its URL, and Trade Republic is supported through its unofficial app API. PINs are stored encrypted. Later, **Sync** in the header, Telegram `/sync`, or chat refreshes every linked bank without asking for the PIN again; approve the logins in the banking apps, then **I approved it** / `/syncconfirm`.
- **File import** — Banks without FinTS (N26, Revolut, PayPal, credit cards): import their CSV export or CAMT.053 file in Banking → **Import file** or `savingstracker tx import`. Re-importing the same file adds nothing twice, and neither does a file for a bank that is also linked. An older file leaves today's balance as it is.
- **Net worth, budgets, subscriptions** — The Overview shows net worth over time (cash + depot securities), monthly budgets per category, and recurring payments with new ones and price increases flagged. Telegram warns daily (07:30) when a budget reaches 80% or 100% and when a subscription appears or gets more expensive.
- **Household vs personal vs depot** — Savings-rate totals use household accounts only. Mark salary accounts as personal so transfers in count as income. Mark or register a depot IBAN so giro↔depot moves become transfers, not spending.
- **Classification** — Priority-ordered rules (`contains`, `equals`, `regex`, `gt`, `lt`). You can recategorize or exclude rows in the transactions table.
- **KPIs** — Safe `asteval` formulas such as `pct(net_cashflow, total_income)`. Built-ins plus custom metrics in the KPIs tab or `/newkpi`.
- **Projections** — Compound growth with adjustable contribution, return, inflation, and horizon.
- **Telegram** — Pair from Settings (not `/start` alone). Commands plus free-text chat if an OpenRouter key is set. Monthly digest on the 1st at 08:00 Europe/Berlin via Celery Beat.

---

## Architecture (short)

```mermaid
graph TB
    subgraph "Clients"
        WEB["React dashboard"]
        TG["Telegram bot"]
        GOOG["Google OAuth"]
    end

    subgraph "App"
        API["FastAPI + session cookie"]
        LLM["OpenRouter chat tools"]
        BANK["FinTS adapter"]
        KPI["KPI / projection / balance sheet"]
    end

    subgraph "Workers"
        W["Celery worker"]
        BEAT["Celery Beat"]
        REDIS[("Redis")]
    end

    subgraph "Data"
        PG[("PostgreSQL 16 volume")]
    end

    WEB --> API
    GOOG --> API
    TG --> API
    API --> BANK & KPI & LLM
    API --> PG
    BEAT --> REDIS --> W
    W --> PG
    W --> TG
```

See [ARCHITECTURE.md](./ARCHITECTURE.md) for modules, ER diagram, and the sync pipeline.

---

## Stack

| Layer | Technology |
|:--|:--|
| API | Python 3.12, FastAPI, Starlette sessions |
| UI | React + TypeScript + Vite (baked into the Docker image) |
| Auth | Google OAuth (Authlib) |
| DB | SQLAlchemy 2 async, PostgreSQL 16, Alembic |
| Queue | Celery 5, Redis 7 |
| Bank | python-fints |
| Bot | python-telegram-bot |
| LLM | OpenRouter |

---

## Quick start (Docker)

### 1. Config

```bash
cp .env.example .env
python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Set at least:

```ini
DB_PASSWORD=changeme
ENCRYPTION_KEY=your-fernet-key
AUTH_SECRET_KEY=long-random-string
GOOGLE_CLIENT_ID=....apps.googleusercontent.com
GOOGLE_CLIENT_SECRET=GOCSPX-...
FINTS_PRODUCT_ID=your-registered-fints-id
```

Google OAuth Web client authorized origins / redirect URIs:

- `http://localhost:8000` and `http://localhost:8000/auth/callback` (local)
- Your public origin and `/auth/callback` in production

Optional:

- `ALLOWED_EMAILS` — login allowlist; listed emails share the household (invites still work)
- `ADMIN_EMAILS` — who can delete other households in Settings
- `PUBLIC_BASE_URL` — e.g. `https://savings.tradercouncil.app` (OAuth callback + secure cookies)
- `OPENROUTER_API_KEY` — fallback; each household can store its own key in Settings
- `TELEGRAM_BOT_TOKEN` — fallback; each household can store its own bot token in Settings

### 2. Run

```bash
docker compose up -d --build
```

Open `http://localhost:8000` and sign in with Google.

Services: Postgres (`5432`), Redis (`6379`), app (`8000`, API + SPA + bot polling), Celery worker, Celery Beat.

Data lives in Docker volumes `pgdata` and `redisdata`. Container or VM restarts keep Postgres. `docker compose down -v` deletes it.

Swagger `/docs` is only enabled when `DEBUG=true`. APIs require a session cookie except `/api/health`, `/login`, and `/auth/callback`.

### Production (Traefik)

Use `docker-compose.prod.yml`: no published app ports, labels for `Host(\`savings.tradercouncil.app\`)`, external Docker network `proxy`, cert resolver `myresolver`. Set `PUBLIC_BASE_URL` to the HTTPS origin.

---

## Local frontend

With the API on port 8000:

```bash
cd frontend
npm ci
npm run dev
```

Vite proxies `/api`, `/login`, `/logout`, and `/auth` to `http://localhost:8000`.

---

## Telegram

1. In Settings, paste a BotFather token (or rely on `TELEGRAM_BOT_TOKEN`).
2. Tap **Connect Telegram** and open the link (or send `/start <code>`).
3. Group chats: mention the bot; add the printed chat id to `TELEGRAM_ALLOWED_CHAT_IDS`.

| Command | What it does |
|:--|:--|
| `/start` | Link with a Settings pairing code, or welcome if already linked |
| `/help` | Command list |
| `/kpis` | Household KPIs this month |
| `/newkpi` | Add a custom formula |
| `/balance` | Income vs expenses |
| `/projection` | Long-term savings projection |
| `/sync` | Start FinTS refresh (approve in the bank app if asked) |
| `/syncconfirm` | Finish sync after app approval |
| `/reset` | Clear chat history |

Free-text chat needs an OpenRouter key. There are no `/accounts` or `/connect` commands; linking the bank is in the web app.

---

## KPI formulas

Examples: `pct(net_cashflow, total_income)`, `pct(category_dining_out_total, total_expense)`, `total_expense / days_in_period`.

Variables include `total_income`, `total_expense`, `net_cashflow`, `days_in_period`, previous-period fields, and `category_<name>_total`. Full list: [docs/KPIS_AND_FORMULAS.md](./docs/KPIS_AND_FORMULAS.md).

---

## Python package & Tilee integration

`savingstracker` builds as a standard Python package (`uv_build`) with a wheels-only core install for headless sync and dashboards such as [Tilee](https://github.com/andretheile/tilee):

```bash
pip install savingstracker          # core: `savingstracker db ...` and `savingstracker sync ...` (wheels only)
pip install "savingstracker[all]"   # full web API, Celery worker, and Telegram bot
```

Packaged SQL migrations (`savingstracker.migrations`) and the runtime contract (`savingstracker/contract.toml`) ship inside the wheel. Database connections preserve `PGOPTIONS` (such as `-c search_path=<schema>`) and `SAVINGSTRACKER_DATABASE_SCHEMA`, so migrations and sync run cleanly under a plain single-schema PostgreSQL role.

```bash
savingstracker db migrate --json
savingstracker db status --json
savingstracker sync login --json              # exit 0 = signed in, exit 3 = TAN / app approval needed
echo OK | savingstracker sync login --code - --json  # resume via stdin after DKB app approval (or TAN)
savingstracker sync once --budget-s 25 --json # incremental refresh + classification + KPI snapshots
savingstracker sync backfill --since 2025-01-01 --json  # NDJSON progress + summary
savingstracker sync status --json             # read-only Postgres + token-dir report (no network)

# Local domain mutations (preserve rule learning, reclassification, and KPI refresh):
savingstracker tx classify <tx-id> "Groceries" --json
savingstracker tx exclude <tx-id> --json
savingstracker tx reclassify --json
savingstracker account set <id-or-iban> --personal --json
savingstracker account add-depot --iban DE... --name "DKB Depot" --json
savingstracker kpi add --name "Dining ratio" --formula "pct(category_dining_out_total, total_expense)" --json
savingstracker kpi eval --json
```

### Supported banks

FinTS/HBCI servers are built in for DKB, ING, comdirect, Consorsbank, norisbank, TARGOBANK, Commerzbank, Deutsche Bank, Postbank, HypoVereinsbank, OLB, apoBank, several Volks-/Raiffeisenbanken and Sparda-Banken (Atruvia), GLS Bank and a few Sparkassen (see `src/savingstracker/banking/banks.py`). Any other FinTS bank works once you enter its FinTS URL (`SAVINGSTRACKER_FINTS_URL`, or the URL field in Banking). Sparkassen and Volksbanken have one server each, so their URL can't be derived from the BLZ. N26 has no FinTS access.

### Several banks and Trade Republic (CLI sync)

Set `SAVINGSTRACKER_BANKS` to sync several logins in one `sync once` / `backfill` run. Each bank gets its own variables, token subdirectory and `sync_state` keys. Without `SAVINGSTRACKER_BANKS` the single-bank variables keep working unchanged.

```bash
SAVINGSTRACKER_BANKS=dkb,tr
SAVINGSTRACKER_BANK_DKB_BLZ=12030000
SAVINGSTRACKER_BANK_DKB_LOGIN=...
SAVINGSTRACKER_BANK_DKB_PIN=...
SAVINGSTRACKER_BANK_TR_TYPE=traderepublic
SAVINGSTRACKER_BANK_TR_LOGIN=+49170...        # phone number
SAVINGSTRACKER_BANK_TR_PIN=1234               # 4-digit app PIN
SAVINGSTRACKER_BANK_TR_IBAN=DE...             # optional: links DKB -> TR transfers to this account
SAVINGSTRACKER_BANK_TR_ROLE=depot             # depot (default) | household | personal
```

```bash
savingstracker sync login --bank tr --json                 # exit 3: confirm in the Trade Republic app
echo OK | savingstracker sync login --bank tr --code - --json  # or the 6-digit authenticator code
savingstracker sync once --budget-s 25 --json              # all banks; `banks` array per bank
```

**Trade Republic has no official banking interface.** Its sync uses Trade Republic's private app API through the [`pytr`](https://github.com/pytr-org/pytr) library (`pip install "savingstracker[traderepublic]"`), signing in the way Trade Republic's web app does. It is read-only (cash balance and timeline bookings; no orders or payouts), but it is unofficial: it can stop working when Trade Republic changes its apps, and using it is at your own risk under Trade Republic's terms. Buys, sells, savings plans, round-ups and saveback are booked as **Depot Transfer**, so they never count as spending. In the web app, pick **Trade Republic** in Banking → **Link account**: its session is stored encrypted in Postgres, and a later sync asks for one approval in the Trade Republic app when the session has expired. The depot's market value (last price × position size) is stored with every sync and counted in net worth.

### Statement files, budgets and insights (CLI)

```bash
savingstracker tx import ~/Downloads/n26.csv --new-account "N26" --json   # CSV (N26, DKB, ING, Revolut, PayPal, Amex, …)
savingstracker tx import camt053.zip --json                                # CAMT: account matched by the IBAN in the file
savingstracker account set "N26" --balance 512.40 --json                   # CSV files carry no balance
savingstracker budget set Groceries 450 --json
savingstracker budget list --json
savingstracker insights networth --months 12 --json
savingstracker insights subscriptions --json
```

CSV columns are recognised by their (German or English) header names, so most exports need no preset. Pending rows and rows in other currencies are skipped; card statements that list charges as positive amounts (American Express) are inverted automatically (`--invert-sign/--keep-sign` overrides). PayPal top-ups and currency conversions are skipped and only purchases are imported. A credit-card or PayPal account counted in household totals sees each purchase once on the card and once as the bank's settlement debit; mark it **Personal** or exclude the settlement bookings.

---

## Tests

You need [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv sync --extra dev
uv run pytest tests/ -q
```

`uv.lock` names the exact version of every Python package. The tests and the Docker image install those; `pip install savingstracker` takes the newest ones that `pyproject.toml` allows. After a change to the packages or the version in `pyproject.toml` run `uv lock`. Dependabot suggests newer versions once a week; `uv lock --upgrade` takes them at once.

The tests in `e2e/` use SavingsTracker as a person does: they sign in, link a bank and work with the page in a browser. Google and the bank are stand-ins (`e2e/outside.py`), so no real account is involved. Each run starts the app with a database of its own and drops it afterwards. `e2e/databases/` holds what release 0.3.1 left behind, to show that an update keeps it.

```bash
docker compose up -d db redis
uv sync --extra e2e
npm ci --prefix frontend
uv run playwright install chromium
uv run pytest e2e/       # add --headed to watch
```

---

## License

[Apache License, Version 2.0](./LICENSE).
