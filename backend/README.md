# CodeLens — backend

The API behind the CodeLens frontend: roles and permissions (there is no sign-in), and (in later phases) turning questions into
safe read-only database queries. It implements [`../frontend/docs/api-contract.md`](../frontend/docs/api-contract.md).

Python 3.12 · FastAPI · SQLAlchemy 2 + Alembic (PostgreSQL) · Redis · LangChain + Azure OpenAI (phase 3)

## Status

| Phase | What | Status |
|---|---|---|
| 1 | Foundation: config, errors, app database, roles, audit log (sign-in was later removed) | **Done** |
| 2 | Data sources: admin wizard endpoints, Azure Key Vault, read-only connection test, schema discovery, catalog | **Done** (PostgreSQL + MySQL) |
| 3 | Asking: streaming pipeline, query validation, masking, Azure OpenAI (LangChain), caches, conversations, export | **Done** |
| + | MCP server: AI assistants (Claude, Copilot, Cursor) ask questions through CodeLens | **Done** |
| 4 | MongoDB, Redis, Snowflake (cost confirmation), SQL Server, Oracle | Next |
| 5 | Admin users/roles, access requests, cache page, usage metrics, audit log & export | |
| 6 | Rate limits everywhere, security test suite, Docker image, Azure deployment notes | |

Not built yet (phase 5): access requests, user/role editing, the admin cache and usage pages, and the audit
log pages — those endpoints return `404`.
Testing a SQL Server, Oracle, Snowflake, MongoDB or Redis connection reports that support is coming (phase 4).

## Run it locally

Needs [uv](https://docs.astral.sh/uv/) and Docker.

```bash
cd backend
cp .env.example .env
# set CODELENS_LOCAL_SECRETS_KEY in .env (the command to generate one is next to it)
docker compose up -d --wait          # app Postgres (5433), Redis, sample DBs — localhost only
uv run alembic upgrade head          # create the tables
uv run uvicorn --factory app.main:create_app --port 8000 --reload
```

Then start the frontend against it (in another terminal):

```bash
cd frontend
npm run dev:api                      # http://localhost:5173, proxies /api to localhost:8000
```

If port 8000 is busy, run uvicorn with `--port 8765` and start the frontend with
`VITE_API_PROXY_TARGET=http://localhost:8765 npm run dev:api`.

Open http://localhost:5173. There is no sign-in: every request acts as one built-in user, **CodeLens User**,
with the roles in `CODELENS_LOCAL_USER_ROLES` (admin + analyst by default). Change that list and restart to see
the app as another role (`business`, `analyst`, `admin`, `auditor`).

**Anyone who can reach the backend has those roles**, so run it only where access is already limited (localhost,
a private network or a VPN).

### Sample databases to connect

Open **Admin → Data sources → Add**, and use one of these (TLS option: *Require encryption* —
the samples use self-signed certificates, so the verifying options correctly fail):

| | PostgreSQL | MySQL |
|---|---|---|
| Host / port | `localhost` / `5434` | `localhost` / `3307` |
| Database | `company` (schema `sales`; `hr` is hidden from the reader) | `sales` |
| Read-only account (accepted) | `codelens_reader` / `reader-dev` | `codelens_reader` / `reader-dev` |
| Writable account (refused) | `codelens_writer` / `writer-dev` | `codelens_writer` / `writer-dev`, or `codelens_role_user` / `role-dev` (writes via a role) |

## Commands

| Command | What it does |
|---|---|
| `uv run pytest` | Tests (SQLite + in-memory Redis; `act_as` in conftest picks the local user's role). Connector tests run against the sample databases when they're up, and are skipped otherwise |
| `uv run ruff check . && uv run ruff format --check .` | Lint and formatting |
| `uv run mypy app` | Type check (strict) |
| `uv run alembic revision --autogenerate -m "…"` | New migration after changing `app/models.py` |
| `uv export --no-dev --no-hashes --format requirements-txt > /tmp/req.txt && uv run pip-audit -r /tmp/req.txt` | Vulnerability audit of runtime dependencies |

Dependencies are locked with hashes in `uv.lock`.

## Configuration

All settings are environment variables prefixed `CODELENS_` (see [`.env.example`](.env.example) and
[`app/config.py`](app/config.py)). With `CODELENS_ENVIRONMENT=production` the app **refuses to start**
unless the public URL uses https, data-source secrets live in Azure Key Vault and data sources on local
addresses are refused.

## Who is using CodeLens

There is no authentication. `GET /api/session` returns the built-in local user (`u-local`), created at startup,
with the roles in `CODELENS_LOCAL_USER_ROLES`. Every endpoint, and the MCP server, acts as that user, so roles
still decide which data sources can be queried, who sees generated SQL and who can export, and every action is
still audited (as that user). There are no cookies, CSRF tokens, session timeouts or step-up checks.

## Data sources

- **Credentials are write-only.** They go to the secret store and are never returned; the API reports only
  `{isSet, updatedAt}`. Production uses **Azure Key Vault** via the backend's managed identity
  (`CODELENS_SECRET_STORE=azure_key_vault`, `CODELENS_KEY_VAULT_URL`); give that identity the *Key Vault Secrets
  Officer* role on the vault (plus purge permission if `CODELENS_KEY_VAULT_PURGE_ON_DELETE=true`). Development
  uses AES-256-GCM encryption in the app database. Secret names use a random per-source id, so they don't reveal
  which database they open.
- **Read-only is proven, not assumed.** PostgreSQL: no superuser/createrole/createdb/replication/bypassrls, no
  INSERT/UPDATE/DELETE/TRUNCATE on any table, no CREATE on any schema. MySQL: every privilege from
  `SHOW GRANTS` — including those through roles — must be SELECT / SHOW VIEW / USAGE. Sessions are also opened
  read-only as a second layer.
- **Encryption is mandatory.** PostgreSQL `verify-full` / `verify-ca` use the operating system's trusted CAs;
  MySQL connections are refused if the server doesn't actually negotiate TLS.
- **The server re-checks everything on save** (see the API contract): connection, read-only, and that exposed
  tables/columns exist.

## Answering questions

```
understanding → routing → (clarify?) → building → (confirm?) → running → summarising → answer
```

1. **Understanding.** Requests to change data ("delete…", "update…") are refused immediately (`write_blocked`).
2. **Routing.** Only enabled sources the person's roles allow (and, for analysts, the ones they picked).
3. **Planning.** The model is given *only* those sources' exposed tables and columns (hidden ones marked),
   descriptions, glossary and example questions — never connection details or data. It replies with one
   SQL query, a clarifying question, or "can't answer". Earlier questions in the conversation are included
   so follow-ups work.
4. **Checking** (`app/pipeline/sql_guard.py`, using sqlglot) — the model's SQL is parsed, not trusted:
   exactly one `SELECT`; no INTO / FOR UPDATE / DDL / DML; no unknown functions (`pg_sleep`, `dblink`,
   `load_file`…); only exposed tables (pinned to their schema) and exposed columns (`*` expands to those only);
   hidden columns are replaced by `NULL` in the output so their values are never even read, and may otherwise
   appear only as `COUNT(column)` — not in filters, grouping, sorting or other functions; a `LIMIT` of the
   source's row limit + 1. A real model gets one retry with the reason if its query is rejected.
5. **Confirming.** `EXPLAIN` estimates the work; above `CODELENS_CONFIRM_ROWS_THRESHOLD` rows the person is
   asked before it runs.
6. **Running** in a read-only transaction on the read-only account, with the source's timeout. Cancel stops
   the database query. Truncated results get a separate `COUNT(*)` for the true total.
7. **Summarising.** With Azure OpenAI and `CODELENS_AI_SHARES_RESULT_ROWS=true`, up to 30 masked rows go to
   the model, marked as data; otherwise a template summary is written and no rows reach the model. A chart is
   added when the shape suits one.

**Caching (two layers, both Redis).** Results are cached per source for the admin's chosen time; the key
includes the source's schema version, the exact SQL and the asker's roles and source access, so cached rows
never cross access boundaries. "Refresh" bypasses it. Model responses are cached with LangChain's cache
interface (`app/llm/cache.py`), keyed on the full prompt — which only contains what that user may see.

**Stored:** conversations (answers are stored *after* masking), the question log, saved questions and feedback.
Generated SQL is removed from responses for roles without `canViewQuery`. Exports enforce `canExport` and the
export row limit, neutralise spreadsheet formulas and add a "Confidential — exported by …" line. Every
question, refusal, cancellation and export is audited, including the SQL that ran.

### AI provider

- **`standin`** (default until Azure is set up): not AI — it matches words to the exposed tables and handles
  counts, totals, averages, top/bottom N (joining through `<table>_id` keys), grouping by a column or by
  day/week/month/quarter/year, and time filters (today, last month, this year, last N days…). It asks which
  table to use when that's unclear. Its SQL passes through the same checks.
- **`azure_openai`**: LangChain `AzureChatOpenAI` with the managed identity (`DefaultAzureCredential`; locally
  `az login`). Give the identity the *Cognitive Services OpenAI User* role on the Azure OpenAI resource, and set
  `CODELENS_AZURE_OPENAI_ENDPOINT` / `_DEPLOYMENT`. Disable public network access on the resource and reach it
  through a private endpoint. Ask legal about Microsoft's abuse-monitoring retention (see the main README).

## MCP server (AI assistants)

AI assistants that speak the [Model Context Protocol](https://modelcontextprotocol.io) — Claude, VS Code
Copilot, Cursor and others — can ask CodeLens questions for a person at **`/api/mcp`** (Streamable HTTP;
stateless, JSON responses, so any server behind a load balancer can answer). Code: `app/mcp_server.py`.

| Tool | What it does |
|---|---|
| `list_data_sources` | The sources this person may use, with example questions |
| `describe_data_source` | Tables, columns (hidden ones marked) and glossary of one source |
| `ask_question` | Plain-English question → summary, result rows, and the SQL if the role may see it |
| `answer_clarification` | Continue a question CodeLens asked to clarify, with the chosen option |
| `confirm_query` | Run a slow query after the person agreed |

**The assistant never touches a database.** Every call runs the same pipeline as the web app: the person's
roles decide which sources they see, every query passes `sql_guard`, hidden columns stay null, the question
rate limit is shared with the web app, and every answer is audited with "via MCP". All tools are read-only
(`readOnlyHint`). At most `CODELENS_MCP_MAX_ROWS` rows go back to the assistant; the answer includes a link to
see the rest in CodeLens, and the conversation shows up in the person's CodeLens history.

**Off by default** (`CODELENS_MCP_ENABLED`): answers go to whichever AI model the employee's assistant uses,
not only the company's Azure OpenAI. Turn it on once the company has approved the assistants.

**No sign-in.** Like the web app, every tool call acts as the built-in local user; assistants connect without a
token. Requests must name CodeLens's own host (DNS-rebinding protection).

### Connecting an assistant locally

Turn MCP on with `CODELENS_MCP_ENABLED=true`, then:

- **Claude Code:** `claude mcp add --transport http codelens http://localhost:5173/api/mcp`
- **VS Code (Copilot agent mode):** `.vscode/mcp.json` →
  `{"servers": {"codelens": {"type": "http", "url": "http://localhost:5173/api/mcp"}}}`
- **MCP Inspector** (try the tools by hand): `npx @modelcontextprotocol/inspector`, transport
  "Streamable HTTP", URL `http://localhost:5173/api/mcp`

Claude Desktop and claude.ai custom connectors reach servers from the internet, so they need CodeLens deployed
on a public `https://` address (not `localhost`).

## Audit log

`audit_events` is append-only: PostgreSQL triggers reject `UPDATE`, `DELETE` and `TRUNCATE`, and each row
stores a SHA-256 of the previous one, so `AuditLog.verify_chain()` reports the first altered row.
Events are written in their own transaction, so denied actions are recorded even when the request fails.

### Database roles (production)

Run migrations as an owner role, and the app as a separate role with only what it needs:

```sql
CREATE ROLE codelens_app LOGIN PASSWORD '…';
GRANT SELECT, INSERT, UPDATE, DELETE ON users, roles, user_roles, preferences, sources, conversations,
  messages, queries, saved_questions, feedback TO codelens_app;
GRANT USAGE ON SEQUENCE messages_seq_seq TO codelens_app;
GRANT SELECT, INSERT ON audit_events TO codelens_app;
GRANT USAGE ON SEQUENCE audit_events_seq_seq TO codelens_app;
```

## Layout

```
app/
  main.py         app factory, lifespan, middleware
  config.py       settings + production safety checks
  errors.py       {code, message} errors, never stack traces
  middleware.py   security headers, no-store, body size cap, log scrubbing
  db.py, models.py, audit.py
  auth/           deps.py (the local user and permission guards), roles.py
  ratelimit.py    fixed-window rate limit in Redis
  api/            session.py, me.py, sources.py, admin_sources.py, admin_roles.py, queries.py, conversations.py
  mcp_server.py   MCP server for AI assistants: tools (reuses api/ and pipeline/)
  pipeline/       engine.py (the question flow), sql_guard.py (query checks), results.py (tables, charts, CSV)
  llm/            base.py, standin.py, azure.py (LangChain + Azure OpenAI), cache.py (LangChain Redis cache)
  sources/        fields.py (allowed settings per type), service.py, connectors/ (postgres, mysql)
  secrets/        store.py (Azure Key Vault, local encrypted store)
migrations/       Alembic (first migration also installs the audit-log triggers)
dev/              sample Postgres/MySQL seed data
tests/
```
