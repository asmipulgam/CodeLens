# CodeLens API contract (frontend ⇄ backend)

The frontend talks to one backend (a "backend-for-frontend", BFF) under `/api` on the **same origin**.
Shapes are defined in [`src/api/types.ts`](../src/api/types.ts) — that file is the source of truth.
The mock backend in [`src/mocks/handlers.ts`](../src/mocks/handlers.ts) is a working reference implementation.

## Security requirements the backend must meet

The browser is not a security boundary. Everything below **must** be enforced server-side:

| # | Requirement |
|---|---|
| 1 | **No sign-in.** There is no authentication: every request acts as one built-in user whose roles the server is configured with. Deploy only where network access is already limited. No cookies or CSRF tokens. |
| 2 | **Authorise every request** by role and data source. Hidden buttons in the UI are only cosmetic. |
| 3 | **Read-only execution.** Generated queries run with read-only DB accounts, a statement allow-list (SELECT / aggregate / read commands), a row limit, and a timeout. Refuse writes with `write_blocked`. |
| 4 | **Masking happens on the server.** Masked values are sent as `null` and flagged (`Column.masked`, `DocumentsResult.maskedPaths`, `RedisEntry.masked`). Unmasked values never leave the server. |
| 5 | **Generated queries** (`Answer.generatedQueries`) are **omitted** unless the user's role has `canViewQuery`. |
| 6 | **Cache isolation.** The LangChain result cache key must include the user's permission scope (roles + source grants + masking policy), so cached rows never cross access boundaries. |
| 7 | **Secrets are write-only.** Connection secrets go to a vault (e.g. HashiCorp Vault / AWS Secrets Manager). `GET` responses only include `{ isSet, updatedAt }`. |
| 8 | **Audit everything**: questions, generated queries, sources, row counts, exports, admin changes. Append-only. |
| 9 | **Exports**: enforce `canExport` and `exportRowLimit`, neutralise spreadsheet formulas (`= + - @`), add a "Confidential — exported by …" line, and audit. |
| 10 | **Headers** on every API response: `Cache-Control: no-store`. Errors are JSON `{ "code": string, "message": string }` with no stack traces. |
| 11 | **Prompt-injection hygiene.** Treat database content as untrusted when it is fed back to the LLM; never let data change which tools or sources a query may use. |

## Errors

All non-2xx responses: `{ "code": "<machine_code>", "message": "<human sentence safe to show users>" }`.
Common codes: `forbidden`, `not_found`, `conflict`, `rate_limited`, `invalid`.
Data-source saves and schema discovery can also return `connection_failed` (couldn't connect) and `not_read_only`
(the account can change data).

## Endpoints

Permission column: which permission the built-in user's roles need (`any` = none).

### Session & profile
| Method | Path | Body → Response | Permission |
|---|---|---|---|
| GET | `/api/session` | → `Session` (`{ user }`: the built-in user, its roles and permissions) | any |
| GET / PUT | `/api/me/preferences` | `Preferences` | any |

### Data sources & catalog
| Method | Path | Body → Response | Permission |
|---|---|---|---|
| GET | `/api/sources` | → `SourceSummary[]` (with the caller's `access`) | any |
| GET | `/api/sources/:id/catalog` | → `SourceCatalog` | access to source |
| POST | `/api/access-requests` | `{ sourceId, reason }` → `AccessRequest` | any |

### Conversations
| Method | Path | Body → Response | Permission |
|---|---|---|---|
| GET | `/api/conversations` | → `ConversationSummary[]` (own only) | any |
| GET | `/api/conversations/:id` | → `Conversation` | owner |
| PATCH | `/api/conversations/:id` | `{ title?, pinned? }` → `ConversationSummary` | owner |
| DELETE | `/api/conversations/:id` | → `204` | owner |
| GET / POST | `/api/saved-questions` | `{ question, sourceIds }` → `SavedQuestion` | any |
| DELETE | `/api/saved-questions/:id` | → `204` | owner |

### Asking questions (streamed)
| Method | Path | Body | Permission |
|---|---|---|---|
| POST | `/api/queries` | `AskRequest` | any |
| POST | `/api/queries/:id/clarify` | `{ optionId }` | owner |
| POST | `/api/queries/:id/confirm` | `{}` | owner |
| POST | `/api/queries/:id/refresh` | `{}` — bypasses the cache | owner |
| POST | `/api/queries/:id/cancel` | → `204` | owner |
| POST | `/api/queries/:id/export` | `{ format: "csv" }` → `text/csv` attachment | `canExport` |
| POST | `/api/feedback` | `FeedbackInput` → `204` | any |

The four streaming endpoints respond with `Content-Type: text/event-stream`. Each event is:

```
event: <type>
data: <JSON-encoded QueryEvent>

```

Order: `started` → `progress`* → exactly one of `clarification` | `confirmation` | `result` | `error`.
`started` carries `{ queryId, conversationId }` (a new conversation is created when none was sent).
Stages: `understanding`, `routing`, `building`, `running`, `summarising`.
Send `confirmation` before expensive queries (e.g. large Snowflake scans) with an estimate.
If the database itself rejects a generated query, the `error` event uses `not_understood` with a general
message; the database's own error text goes only to logs and the audit trail. `timeout` and `source_offline`
carry the `source`. The backend also sends `X-Accel-Buffering: no` on these responses.
Disable proxy buffering for these routes (see `deploy/nginx.conf`).

### Admin (`canAdmin`)
| Method | Path | Body → Response |
|---|---|---|
| GET | `/api/admin/sources` | → `AdminSource[]` |
| GET | `/api/admin/sources/:id` | → `AdminSourceDetail` (no secret values) |
| POST | `/api/admin/sources` | `SourceConfigInput` → `AdminSourceDetail` |
| PUT | `/api/admin/sources/:id` | `SourceConfigInput` (omitted secrets are kept) → `AdminSourceDetail` |
| PATCH | `/api/admin/sources/:id` | `{ enabled }` → `AdminSource` |
| DELETE | `/api/admin/sources/:id` | → `204` (delete secrets from the vault too) |
| POST | `/api/admin/sources/:id/check` | → `AdminSource` |
| POST | `/api/admin/sources/test` | `ConnectionProbeInput` → `ConnectionTestResult` — must verify the account is **read-only** |
| POST | `/api/admin/sources/discover` | `ConnectionProbeInput` → `DiscoveredSchema` |
| GET | `/api/admin/users` | → `AdminUser[]` |
| PUT | `/api/admin/users/:id/roles` | `{ roleIds }` → `AdminUser` |
| GET / POST | `/api/admin/roles` | `RoleInput` → `RoleDefinition` |
| PUT | `/api/admin/roles/:id` | `RoleInput` → `RoleDefinition` |
| GET | `/api/admin/access-requests?status=` | → `AccessRequest[]` |
| POST | `/api/admin/access-requests/:id/decision` | `{ decision: "approve"\|"reject", note }` → `AccessRequest` |
| GET | `/api/admin/cache` | → `CacheOverview` |
| PATCH | `/api/admin/cache/sources/:id` | `{ ttlSeconds }` → `CacheOverview` |
| POST | `/api/admin/cache/clear` | `{ sourceId? }` → `CacheOverview` |
| GET | `/api/admin/metrics?range=7d\|30d` | → `UsageMetrics` |

The server never trusts the wizard's own test: **create and update re-test the connection** (it must be read-only)
and **re-discover the schema**, then check every exposed table and column really exists and take column types
from the database. If only descriptions or access change while the database is unreachable, the last discovered
schema is used and the source is marked `offline`. Discovery is refused for accounts that aren't read-only.
Connection settings are checked against a per-type allow-list (unknown keys are rejected), TLS is mandatory, and
in production sources on loopback/link-local addresses are refused.

### Audit (`canAudit`)
| Method | Path | Body → Response |
|---|---|---|
| GET | `/api/audit?q&user&sourceId&action&outcome&range&queryId&page&pageSize` | → `Page<AuditEntry>` |
| POST | `/api/audit/export` | `AuditFilters` → `text/csv` (the export itself is audited) |
