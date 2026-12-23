# CodeLens

Ask company data questions in plain English. CodeLens lets non-technical employees query the
company's connected databases (SQL, Snowflake, MongoDB, Redis and more) without waiting for an
engineer. Answers come from safe, read-only queries; repeated questions are served from a
LangChain-backed cache; and every action is audited.

**[Try the live demo →](https://asmipulgam.github.io/CodeLens/)** It runs entirely in your browser on
sample data (no real databases, nothing sent anywhere). There is no sign-in: it opens straight into the app.

| Part | Status |
|---|---|
| [`frontend/`](frontend/) | Built: React + TypeScript app with a mock backend. See [frontend/README.md](frontend/README.md). |
| [`backend/`](backend/) | Phases 1–3 of 6 done: roles and permissions (no sign-in), audit log; data sources (PostgreSQL, MySQL); asking questions with checked, read-only SQL, caching and history; an **MCP server** so AI assistants (Claude, Copilot, Cursor) can ask questions with the same permissions. See [backend/README.md](backend/README.md). |

## Decisions

- **AI model:** runs through the company's own **Microsoft Azure** subscription (Azure OpenAI / AI Foundry),
  using a managed identity and a private endpoint. Questions and table structures stay under the company's
  existing Azure agreement.
- **No sign-in:** CodeLens has no authentication. Everyone who can reach it acts as one built-in user
  whose roles come from `CODELENS_LOCAL_USER_ROLES`, so only run it where access is already limited
  (a private network or VPN).
