# AgentArena Backend

Production-oriented **Python + FastAPI** backend. **Backend only — no frontend, no login system.**
Authentication comes from an existing provider; this backend validates tokens and enforces workspace permissions.

**Roles (only two):** `manager` and `member`.

**Stack:**
- Python 3.12+, FastAPI, Pydantic v2
- PostgreSQL (Neon, free) + SQLAlchemy 2.x + Alembic
- Redis + ARQ workers (durable agent runs and document processing)
- pypdf / python-docx / openpyxl for real document extraction
- Vector search over stored embeddings (pgvector ANN optional on Postgres)
- Cloudflare R2 / S3-compatible storage (S3 path needs credentials; local disk is the default)
- SQLite for local dev/tests (same models, no install needed)

## Quick start (local, no login provider)

Requires Python 3.12+. Run every command from inside the `backend\` folder:

```powershell
cd "page by page\backend"
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

Open http://localhost:8000/docs for interactive API docs.

With `AUTH_MODE=disabled` (default in `.env.example`) the API uses `DEV_USER_ID` as the caller — for local development/tests only. **Never use disabled mode in production.**

## Production auth configuration (existing provider)

Set in `.env`:

```
AUTH_MODE=jwt
AUTH_JWKS_URL=https://<provider>/.well-known/jwks.json
AUTH_ISSUER=https://<provider>/
AUTH_AUDIENCE=<your-api-audience>
AUTH_ALGORITHM=RS256
```

Or for HS256 providers: `AUTH_SECRET=<secret>` and `AUTH_ALGORITHM=HS256`.
The backend validates signature, issuer, audience, expiry, extracts `sub`, resolves/creates the internal user, and enforces workspace isolation on every request.

## Phase 2 — implemented ✅

| Area | Status |
|---|---|
| Workspace create / list / get / update / soft-delete | ✅ Fully implemented |
| Workspace settings (JSON), metadata | ✅ Fully implemented |
| Members: list, role assign (manager/member), remove | ✅ Fully implemented |
| Member preferences (own) | ✅ Fully implemented |
| Invitations: create, list, revoke, accept by token | ✅ Fully implemented |
| Workspace switching data (`/switch`) | ✅ Fully implemented |
| Activity records (audit trail) | ✅ Fully implemented |
| Identity dependency (external JWT validation) | ✅ Implemented, needs provider config in prod |
| Workspace isolation + Manager/Member gates | ✅ Fully implemented |
| Alembic migration `0001_phase2` | ✅ Implemented |
| Tests (API + service, isolation, role gates) | ✅ Implemented |

Endpoints: `POST/GET /api/v1/workspaces`, `GET/PATCH/DELETE /api/v1/workspaces/{id}`,
`POST /api/v1/workspaces/{id}/switch`, `POST /api/v1/workspaces/accept-invitation`,
`GET /api/v1/workspaces/{id}/members`, `PATCH .../members/{id}/role`,
`DELETE .../members/{id}`, `PATCH .../members/me/preferences`,
`GET/POST .../invitations`, `POST .../invitations/{id}/revoke`,
`GET .../activity`.

All errors use one format: `{"error": {"code": "...", "message": "...", "details": ...}}`
(`details` only on validation errors).

## Phase 3 — implemented ✅

| Area | Status |
|---|---|
| Projects: CRUD (soft delete, Manager-gated), owner = workspace member | ✅ Fully implemented |
| Tasks: CRUD, status (`todo/in_progress/done/cancelled`), priority (`low/medium/high/urgent`), due date, assignment, `completed_at` auto-set/cleared | ✅ Fully implemented |
| Task filters: status, priority, project, assignee, label, search; sort by created/due_date/priority; `limit`/`offset` + `X-Total-Count` header | ✅ Fully implemented |
| Labels: create/list/update, delete (Manager-gated), unique per workspace; attach via create/update or `POST .../tasks/{id}/labels` | ✅ Fully implemented |
| Comments on tasks: create/list/edit/delete (author or Manager), soft delete | ✅ Fully implemented |
| Task history: every change recorded (`task.created/updated/assigned/labels_changed/commented/deleted`), `GET .../tasks/{id}/history` | ✅ Fully implemented |
| Deleting a project detaches its tasks (tasks are kept) | ✅ Fully implemented |
| Workspace isolation: resources never resolve outside their workspace; non-members get 403 | ✅ Fully implemented |
| Alembic migration `0002_phase3` | ✅ Implemented |
| Tests (API + service role gates, isolation, filtering) | ✅ Implemented |

Endpoints (all under `/api/v1/workspaces/{workspace_id}`):
`POST/GET /projects`, `GET/PATCH/DELETE /projects/{project_id}`,
`POST/GET /tasks`, `GET/PATCH/DELETE /tasks/{task_id}`,
`POST /tasks/{task_id}/assign`, `POST /tasks/{task_id}/labels`,
`GET /tasks/{task_id}/history`, `GET/POST /tasks/{task_id}/comments`,
`PATCH/DELETE /tasks/{task_id}/comments/{comment_id}`,
`POST/GET /labels`, `PATCH/DELETE /labels/{label_id}`.

Rules:
- Any workspace member can create/edit projects, tasks, labels and comments.
- **Manager only:** delete project, delete task, delete label.
- Assignee/owner must be a member of the same workspace, otherwise `400`.
- Comment edit/delete: author or Manager only, otherwise `403`.

## Phase 4 — multiplayer communication ✅ (31 tests passing)

| Area | Status |
|---|---|
| Channels: create (public/private, unique slug), list, get, update, archive (Manager), join/leave | ✅ Fully implemented |
| Conversation members: add/remove, conversation-level admin role | ✅ Fully implemented |
| DMs: 1:1 get-or-create (idempotent), group DMs | ✅ Fully implemented |
| Messages: persistent, edit/delete (author or Manager), soft delete | ✅ Fully implemented |
| Threads/replies: top-level reply only (nested replies rejected), `reply_count`, thread listing | ✅ Fully implemented |
| Attachments metadata + voice metadata on messages | ✅ Fully implemented (binary storage is Phase 6) |
| Mentions: validated workspace members, stored on message, mention notification events | ✅ Fully implemented |
| Reactions: add (409 on duplicate), remove | ✅ Fully implemented |
| Pinning: pin/unpin + pinned list per conversation | ✅ Fully implemented |
| Read receipts: mark read by message, unread counts | ✅ Fully implemented |
| WebSocket: authenticated (`/workspaces/{id}/ws`), presence online/offline, typing indicators (5s TTL), live message/reaction/read/conversation events, mention notifications, reconnect-safe | ✅ Fully implemented |
| Presence: in-memory + Redis mirror/pub-sub when configured (best-effort) | ✅ Fully implemented |
| Alembic migration `0003_phase4` | ✅ Implemented |
| Tests (channels, DMs, messages, threads, reactions, read receipts, isolation, live WebSocket) | ✅ Implemented and passing |

Endpoints (all under `/api/v1/workspaces/{workspace_id}`):
`POST/GET /channels`, `GET/PATCH /channels/{id}`, `POST /channels/{id}/archive|join|leave`,
`GET /conversations`, `POST /conversations/dm`, `POST /conversations/group`,
`GET /conversations/{id}`, `GET/POST /conversations/{id}/members`,
`DELETE /conversations/{id}/members/{user_id}`,
`POST/GET /conversations/{id}/messages`, `GET /conversations/{id}/messages/pinned`,
`GET /conversations/{id}/messages/{message_id}`, `GET .../messages/{message_id}/thread`,
`PATCH/DELETE .../messages/{message_id}`, `POST .../messages/{message_id}/pin|unpin`,
`POST/DELETE .../messages/{message_id}/reactions`,
`POST /conversations/{id}/read`, `GET /conversations/{id}/unread-count`,
`WS /workspaces/{id}/ws?conversation_id={id}`.

Rules:
- Public channels: any workspace member can read; posting requires joining.
- Private channels, DMs, groups: members only (403 otherwise).
- Channel update: Manager, channel admin, or creator. Archive: Manager only.
- Message edit/delete: author or workspace Manager.
- Archived channels reject new messages and joins.

WebSocket client events: `{"type":"ping"}`,
`{"type":"typing","conversation_id":"...","is_typing":bool}`.
Server events: `connected`, `pong`, `presence.online|offline|typing`,
`message.created|updated|deleted|pinned|unpinned`, `reaction.added|removed`,
`read_receipt.updated`, `conversation.created|updated|archived|member_joined|member_left|members_added|member_removed`,
`notification.mention`.

## Phase 5 — agents, swarm orchestration, workers ✅ (48 tests passing)

| Area | Status |
|---|---|
| Agent CRUD: name, slug, description, system prompt, character/color, provider/model override, temperature, max_tokens, enabled tools, active flag; soft delete | ✅ Fully implemented |
| Each agent gets its own `system_user_id` so its messages have a real, distinguishable author | ✅ Fully implemented |
| Provider-independent LLM client: any OpenAI-compatible HTTP API (OpenAI, Ollama `/v1`, Groq, OpenRouter, LM Studio…) with tool calling | ✅ Fully implemented, **needs `LLM_BASE_URL` + `LLM_MODEL`** |
| Honest unconfigured state: with no provider credentials, runs fail with the real reason — nothing is faked (`GET .../llm/status`) | ✅ Fully implemented |
| Agent execution engine: system prompt + conversation history + task context, tool loop bounded by `AGENT_MAX_TOOL_ROUNDS`, result persisted, optional reply posted to the channel | ✅ Fully implemented |
| Built-in tools: `list_tasks`, `create_task`, `update_task_status` — enforced per agent (a tool not on the agent is refused by the engine, not the prompt) | ✅ Fully implemented |
| Agent runs: durable rows (`queued → running → succeeded/failed/cancelled`), cancel, list with filters + `X-Total-Count`, real token/latency/provider metadata | ✅ Fully implemented |
| Smart router: agents linked to a conversation respond on `mention` (`@slug`) or `always`; `manual` only on explicit invoke. Deterministic rules, no LLM spent on routing; agent messages never re-trigger routing | ✅ Fully implemented |
| Swarm orchestration: LLM planner produces validated JSON steps → each step is a **real** AgentRun by its own agent → outputs feed later steps → real synthesis run. Planner failure fails the swarm with the real reason | ✅ Fully implemented |
| Durable workers: ARQ (`arq app.workers.worker.WorkerSettings`) when `AGENT_EXECUTION_MODE=arq`, in-process asyncio dispatch otherwise. Run rows are committed before dispatch, so queued work survives restarts | ✅ Implemented, ARQ path needs Redis |
| Workspace isolation + role gates: agent management Manager-only (or conversation admin for links); members may invoke agents and start swarms | ✅ Fully implemented |
| Alembic migration `0004_phase5` (upgrade, downgrade, re-upgrade, no model drift) | ✅ Verified |
| Tests (17: CRUD, tools, tool-gating, router modes, real multi-agent swarm, unconfigured honesty, isolation, cancel) | ✅ Implemented and passing |

Endpoints (all under `/api/v1/workspaces/{workspace_id}`):
`POST/GET /agents`, `GET/PATCH/DELETE /agents/{agent_id}`,
`POST /agents/{agent_id}/invoke` (202, returns queued run),
`POST/GET /conversations/{id}/agents`, `PATCH/DELETE /conversations/{id}/agents/{agent_id}`,
`GET /agent-runs?agent_id=&status=`, `GET /agent-runs/{run_id}`, `POST /agent-runs/{run_id}/cancel`,
`POST/GET /swarms`, `GET /swarms/{swarm_id}`, `POST /swarms/{swarm_id}/cancel`,
`GET /llm/status`.

Rules:
- **Manager only:** create/update/delete agent. Linking agents to a conversation: Manager or conversation admin.
- Any member may invoke an active agent or start a swarm in their workspace.
- A linked agent in `mention` mode responds only when `@<slug>` or `@<name>` appears; `always` responds to every human message; `manual` only when invoked directly.
- An agent can only call tools listed on it; the engine refuses anything else.
- Execution is asynchronous: invoke/swarm return immediately with a `queued` run; poll the run endpoint for status and result.

### Enabling real LLM execution

Set these in `.env`, then restart the API:

```
LLM_BASE_URL=http://localhost:11434/v1     # Ollama locally, or your provider's base URL
LLM_MODEL=llama3.1:8b
LLM_API_KEY=                               # empty is fine for local Ollama/LM Studio
```

Any OpenAI-compatible endpoint works. Until then `GET .../llm/status` reports `configured: false` and agent runs fail with that reason rather than returning a fabricated answer.

### Durable workers (optional, production)

```
pip install -e ".[dev]"
arq app.workers.worker.WorkerSettings
```

Set `AGENT_EXECUTION_MODE=arq` and `REDIS_URL`. In `inline` mode (default) runs execute in-process — the same engine, same records, just not durable across a restart.

## Phase 6 — Company Brain ✅ (68 tests passing)

| Area | Status |
|---|---|
| Document upload (multipart), pasted text, files shared into a channel | ✅ Fully implemented |
| Real text extraction: PDF (per page), DOCX (paragraphs + tables), XLSX (per sheet), CSV, TXT/MD/JSON/log | ✅ Fully implemented, parsers installed |
| Unsupported/corrupt/empty files rejected or failed with a real, specific reason | ✅ Fully implemented |
| Storage: local disk by default, S3-compatible (R2/Supabase/S3/MinIO) when configured; downloads only through an authorized route | ✅ Fully implemented, S3 path needs credentials |
| Chunking: paragraph-aware with overlap, deterministic, coverage-preserving | ✅ Fully implemented |
| Embeddings: any OpenAI-compatible `/embeddings` endpoint; vectors stored per chunk | ✅ Fully implemented, **needs `EMBEDDING_BASE_URL` + `EMBEDDING_MODEL`** |
| Semantic search (cosine over real vectors) + keyword search over real chunk text; `mode=auto` picks what is actually possible and says why | ✅ Fully implemented |
| Knowledge graph: LLM extraction per chunk, **validated against the chunk text** — entities not present in the source are dropped, relations with unknown endpoints are dropped | ✅ Fully implemented, **needs `LLM_BASE_URL` + `LLM_MODEL`** |
| Graph is progressive: entities dedupe across documents and accumulate `mention_count`; API reports real row counts only | ✅ Fully implemented |
| Document lifecycle: list/filter, get, chunks, download, update title/folder/tags, soft delete, reprocess | ✅ Fully implemented |
| Async durable processing: `uploaded → extracting → chunking → embedding → graphing → ready`, failures recorded per document; ARQ job `run_document` | ✅ Fully implemented |
| Workspace isolation: documents, chunks, search results and graph never resolve outside their workspace | ✅ Fully implemented |
| Alembic migration `0005_phase6` (upgrade, downgrade, re-upgrade, no model drift) | ✅ Verified |
| Tests (20: extraction, chunking, encodings, unsupported files, pipeline, embeddings, both search modes, grounded graph, dedupe, isolation) | ✅ Implemented and passing |

Endpoints (all under `/api/v1/workspaces/{workspace_id}`):
`POST /documents` (multipart), `POST /documents/text`, `POST /conversations/{id}/documents`,
`GET /documents?search=&status=&folder=`, `GET/PATCH/DELETE /documents/{id}`,
`GET /documents/{id}/chunks`, `GET /documents/{id}/download`,
`POST /documents/{id}/reprocess`,
`GET /brain/search?q=&mode=auto|semantic|keyword`,
`GET /brain/graph`, `GET /brain/entities`, `GET /brain/entities/{id}`, `GET /brain/status`.

Rules:
- Any workspace member can upload, read, search and reprocess. Delete: uploader or Manager.
- `source_kind` is always a real origin: `upload`, `text`, or `file` (shared in a conversation, which requires conversation membership).
- A document is `ready` even when embeddings or graph extraction were unavailable — the real reason is recorded in `error` as a `Partial:` note, and `/brain/status` reports capability separately.
- Graph counts are `SELECT COUNT(*)` over extracted rows. There are no synthetic nodes or counters.

### Enabling semantic search and the knowledge graph

```
# embeddings (semantic search)
EMBEDDING_BASE_URL=http://localhost:11434/v1
EMBEDDING_MODEL=nomic-embed-text

# chat LLM (knowledge graph extraction)
LLM_BASE_URL=http://localhost:11434/v1
LLM_MODEL=llama3.1:8b
```

Then `POST /documents/{id}/reprocess` for existing documents. Until configured, `GET /brain/status` reports `configured: false`, search falls back to keyword mode with a note, and graph counts stay at zero — nothing is invented.

Large corpora: embeddings are computed in batches (`KNOWLEDGE_EMBED_BATCH_SIZE`) and vectors are stored as JSON so the same code runs on SQLite and PostgreSQL. On Postgres, pgvector ANN indexing can be added later without changing the API — exact cosine search is the current, correct behavior.

## Phase 7 — external integrations ✅ (97 tests passing, 29 new)

| Area | Status |
|---|---|
| Provider registry: Gmail, Google Drive, Google Calendar, Outlook, Teams, Jira, Confluence, Slack, GitHub, Notion, Linear, Salesforce, HubSpot, Vercel | ✅ Fully implemented |
| Every provider carries its **real** OAuth authorize/token URLs, scopes and a real verification endpoint | ✅ Fully implemented |
| OAuth 2.0 authorization-code flow with PKCE (S256) where supported; `access_type=offline`/`prompt=consent` for Google refresh tokens | ✅ Fully implemented |
| Single-use, expiring `state` row binds the callback (which arrives with no bearer token) to the Manager who started the flow | ✅ Fully implemented |
| Credentials encrypted at rest with Fernet (AES-128-CBC + HMAC-SHA256); storing refused outright when no key is set | ✅ Fully implemented |
| Token refresh for providers that issue refresh tokens; GitHub PAT/Notion/Linear/HubSpot/Vercel static-token connections | ✅ Fully implemented |
| Connection is `connected` **only** after a real provider API probe succeeds; failures store the provider's own error and set `error` | ✅ Fully implemented |
| Tokens never leave the server: no route, schema or log prints an access token; UI sees only `credential_hint` (last 4 chars) | ✅ Fully implemented |
| Honest capability report: `/integrations/status` lists configured vs unconfigured providers and the exact missing env vars | ✅ Fully implemented |
| Alembic migration `0006_phase7` (upgrade, downgrade, re-upgrade, no model drift) | ✅ Verified |
| Tests (29: registry, encryption, catalog, OAuth start/callback, state replay/expiry, encryption refusal, probes, refresh, isolation) | ✅ Implemented and passing |

Endpoints:

```
GET    /api/v1/integrations/providers                          catalog + honest config state
GET    /api/v1/integrations/oauth/{provider}/callback          browser redirect (state is the auth binding)
GET    /api/v1/integrations/oauth/{provider}/result            plain-JSON result when no SPA is configured
GET    /api/v1/workspaces/{id}/integrations                    connected accounts
GET    /api/v1/workspaces/{id}/integrations/status             capability + connection report
POST   /api/v1/workspaces/{id}/integrations/oauth/{provider}/start
POST   /api/v1/workspaces/{id}/integrations/{provider}/token   static token connection
GET    /api/v1/workspaces/{id}/integrations/{iid}
POST   /api/v1/workspaces/{id}/integrations/{iid}/verify
POST   /api/v1/workspaces/{id}/integrations/{iid}/refresh
DELETE /api/v1/workspaces/{id}/integrations/{iid}
```

Rules:
- Connecting, verifying, refreshing and disconnecting require **Manager**. Members can read the connection list and status.
- A provider is `configured: true` only when this server holds that vendor's OAuth client id + secret. Otherwise `start` returns 400 naming every missing environment variable.
- Credentials are written as Fernet ciphertext. With `INTEGRATIONS_ENCRYPTION_KEY` unset, connect endpoints refuse with 400 — there is no plaintext fallback.
- Disconnect is a hard delete, because the row itself is what holds the ciphertext.
- `GET /integrations/oauth/{provider}/result` exists so the flow is usable without a frontend; it returns the same status JSON.

### Enabling a provider (example: GitHub)

Generate a credential encryption key once:

```powershell
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Then set in `.env`:

```
INTEGRATIONS_ENCRYPTION_KEY=<the key you generated>
INTEGRATIONS_REDIRECT_BASE_URL=https://your-api.example.com
GITHUB_CLIENT_ID=<from your GitHub OAuth app>
GITHUB_CLIENT_SECRET=<from your GitHub OAuth app>
```

Register `https://your-api.example.com/api/v1/integrations/oauth/github/callback` as the callback URL in the provider's app settings. `GET /api/v1/integrations/providers` returns the exact `redirect_uri` to register for each provider.

Vendor credential groups (one OAuth app per vendor covers all its products):

| Vendor env prefix | Covers |
|---|---|
| `GOOGLE_` | Gmail, Google Drive, Google Calendar |
| `MICROSOFT_` | Outlook, Teams |
| `ATLASSIAN_` | Jira, Confluence |
| `SLACK_`, `GITHUB_`, `NOTION_`, `LINEAR_`, `SALESFORCE_`, `HUBSPOT_`, `VERCEL_` | that product |

Until a vendor is configured, `/integrations/status` lists it under `unconfigured_providers` and connect attempts fail with the missing variable names — connectivity is never faked.

## Phase 8 — analytics ✅ (117 tests passing, 20 new)

| Area | Status |
|---|---|
| Overview report: workspace totals, tasks (status, throughput, cycle time, overdue), projects (progress), communication (human vs agent split, daily series), agents (runs, success rate, tokens, latency, tools), Company Brain (documents, chunks, embeddings, graph size), people, integrations | ✅ Fully implemented |
| Every number is a `SELECT`/`COUNT`/`AVG` over rows stored by earlier phases — computed live on each request, never cached, never invented | ✅ Fully implemented |
| Rates are `null` when the denominator is empty (not a fabricated `0%`) | ✅ Fully implemented |
| **Costs are never invented.** `cost` is `null` unless `ANALYTICS_TOKEN_PRICE_*` rates are configured; when set, it is `label: "estimate_from_configured_rates"`, and `actual_cost` is always `null` — AgentArena does not ingest billing data | ✅ Fully implemented |
| Usage coverage is reported (runs that actually reported tokens), so an average over 1 of 40 runs is visible as such | ✅ Fully implemented |
| Snapshots: a Manager records a recomputation; the stored payload is exactly what was computed. Trends are read **only** from recorded snapshots — no back-fill or interpolation; with none recorded the trend endpoint explains that | ✅ Fully implemented |
| Daily snapshots upsert per workspace per UTC day; manual snapshots are always new rows | ✅ Fully implemented |
| Workspace isolation on every read; snapshot recording/deletion requires Manager | ✅ Fully implemented |
| Alembic migration `0007_phase8` (upgrade, downgrade, re-upgrade, no model drift) | ✅ Verified |
| Tests (20: empty-workspace honesty, seeded-row exact counts, windows, coverage, cost labelling, snapshot/trend, isolation) | ✅ Implemented and passing |

Endpoints (all under `/api/v1/workspaces/{workspace_id}`):

```
GET    /analytics/overview?days=30            (or ?start=&end=)
GET    /analytics/status                      capability + cost honesty report
GET    /analytics/trend?limit=30              recorded-snapshot series only
POST   /analytics/snapshots                   record a snapshot (Manager)
GET    /analytics/snapshots?period=daily|manual
GET    /analytics/snapshots/{id}              full stored payload
DELETE /analytics/snapshots/{id}              (Manager)
```

Rules:
- Any member can read the overview, trend and snapshot list. Recording or deleting snapshots requires **Manager**.
- A null rate (`completion_rate`, `agent_share`, `success_rate`, `avg_cycle_hours`, …) means the window had no denominator; it is **not** a measured zero.
- Human vs agent message split uses the real author identity: agents post as their own system users, so the split is data, not a guess.
- `POST /analytics/snapshots` with `{"period": "daily"}` upserts today's row; `{"period": "manual"}` (default) always adds a new row.

### Enabling cost estimates (optional)

```
ANALYTICS_TOKEN_PRICE_INPUT_PER_MILLION=3.0
ANALYTICS_TOKEN_PRICE_OUTPUT_PER_MILLION=15.0
```

With both unset (the default), costs are `null`. With them set, the report's
`agents.cost` contains an estimate computed from the token counts your
provider reported — and `actual_cost` stays `null` until a real billing
integration exists. `GET /analytics/status` reports which mode you are in.

## Phase 9 — automations ✅ (139 tests passing, 22 new)

| Area | Status |
|---|---|
| Rule engine: trigger + optional condition + ordered action steps, stored per workspace | ✅ Fully implemented |
| Real triggers wired into existing services: `task.created`, `task.updated`, `task.status_changed`, `message.posted`, `agent.run.succeeded/failed`, `document.ready` (+ `manual`, `schedule` reserved) | ✅ Fully implemented |
| Conditions are a safe JSON DSL (`all`/`any`/`not`, leaf field+operator+value) — evaluated by one pure function, never `eval`; invalid trees are rejected at save time and unknown/missing fields **fail closed** | ✅ Fully implemented |
| Actions are a closed registry calling the real services: `create_task`, `update_task_status`, `assign_task`, `post_message`, `invoke_agent`, `record_activity` — a rule cannot name arbitrary code, URLs or SQL | ✅ Fully implemented |
| Human approval: gated steps (rule-level flag, per-step flag, or destructive defaults such as `invoke_agent`/`update_task_status`) stop as `awaiting_approval` with a Manager-only decision; approve resumes the same execution row, reject/expire stops it as `rejected`. Approvals carry summaries and expire after `AUTOMATION_APPROVAL_TTL_SECONDS` | ✅ Fully implemented |
| Retries: a failing step retries up to `max_retries` with exponential backoff; after the budget the execution is `failed` with the step's real error and the attempts recorded — the durable dead-letter record | ✅ Fully implemented |
| Loop prevention, three layers: causal **depth cap** (`AUTOMATION_MAX_DEPTH`, over-cap executions recorded `blocked_loop` and never run actions), **system-event quota** per trailing window, and depth stamping on every automation-caused domain event (`caused_by_execution_id`) | ✅ Fully implemented |
| Automation actor is a dedicated internal system user per workspace (member-scoped, cannot act outside its workspace); authorship of automation-created records is attributable and distinguishable from a person | ✅ Fully implemented |
| Publications happen only **after** the triggering transaction commits and never raise into the caller — an automation failure cannot break the user action that fired it | ✅ Fully implemented |
| Executions are durable rows in both inline and ARQ modes (`run_automation` worker); the engine never leaves a run stuck queued/running on crash | ✅ Fully implemented |
| Workspace isolation on rules, executions and approvals; rule management and decisions are Manager-only, reads are member-open | ✅ Fully implemented |
| Alembic migration `0008_phase9` (upgrade, downgrade, re-upgrade, no model drift) | ✅ Verified |
| Tests (22: conditions, CRUD/permissions, four live triggers, retry budget, approval gate + rejection + expiry, depth-cap loop termination, workspace scoping, disabled rules) | ✅ Implemented and passing |

Endpoints (all under `/api/v1/workspaces/{workspace_id}` unless noted):

```
GET    /api/v1/automations/catalog
POST   /automations                                create a rule (Manager)
GET    /automations?trigger=&enabled_only=
GET    /automations/{id}
PATCH  /automations/{id}                         (Manager)
DELETE /automations/{id}                         (Manager, soft delete)
POST   /automations/{id}/trigger                 manual run (Manager)
GET    /automations/executions?automation_id=&status=
GET    /automations/executions/{id}
POST   /automations/executions/{id}/decide       {approve, note} (Manager)
GET    /automations/approvals?status=
GET    /automations/status                       limits + pending/blocked/failed counts
```

Rules:
- Events carry identifiers and enum values only — never message bodies, prompts, or credentials.
- A step that needs approval **never** runs before a Manager decides. `invoke_agent` and `update_task_status` are approval-gated by default.
- Self-triggering rules terminate: each automation-caused event increments depth, and over-cap executions are recorded `blocked_loop` with no actions run.
- Conditions fail closed: a missing field or unknown operator means "do not run", not "run anyway".

### Example

```json
POST /api/v1/workspaces/{id}/automations
{
  "name": "Triage urgent tasks",
  "trigger": "task.created",
  "condition": {"field": "task.priority", "op": "eq", "value": "urgent"},
  "actions": [
    {"type": "create_task", "title": "Triage: investigate urgent task"},
    {"type": "post_message", "conversation_id": "<channel-id>", "body": "An urgent task was just created."}
  ]
}
```

## Not implemented yet (by design — later phases)

_None — Phases 2–9 are all implemented._

## Run tests

```powershell
cd "page by page\backend"
pytest
```

Tests use a temporary SQLite database and `AUTH_MODE=disabled`.

## Deploy (free)

Recommended free path: **Oracle Cloud Free VPS** (backend) + **Neon PostgreSQL** (database) + **Cloudflare R2** (files, Phase 6+). See `.env.example` for settings.
