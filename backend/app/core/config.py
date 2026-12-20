from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "AgentArena API"
    app_env: str = "development"
    app_debug: bool = True
    api_v1_prefix: str = "/api/v1"

    database_url: str = "sqlite+aiosqlite:///./agentarena_dev.db"

    # Auth provider integration (no login built here).
    # auth_mode: "disabled" = local dev only, uses DEV_USER_ID.
    #            "jwt"      = validate tokens from configured provider.
    auth_mode: str = "disabled"
    auth_jwks_url: str = ""
    auth_issuer: str = ""
    auth_audience: str = ""
    auth_algorithm: str = "RS256"
    auth_secret: str = ""
    dev_user_id: str = "dev-user-1"
    dev_user_email: str = "dev@agentarena.local"

    # Passwordless email-code sign-in (Phase 10). Codes are 6 digits, hashed
    # at rest, single-use, short-lived, attempt-capped.
    auth_code_ttl_seconds: int = 600
    auth_code_resend_cooldown_seconds: int = 30
    auth_code_max_attempts: int = 5
    # Access-token lifetime for tokens minted by email-code sign-in.
    auth_code_token_ttl_seconds: int = 7 * 24 * 3600
    # Local development only: when true and SMTP is unset, the code is also
    # returned in the request response so the flow can be tested without a
    # mail server. NEVER enable in production (anyone could sign in as anyone).
    auth_code_dev_delivery: bool = False
    # SMTP delivery for sign-in codes. Empty host = log-only dev delivery.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = "login@agentpark.si"
    smtp_use_tls: bool = True
    smtp_timeout_seconds: float = 15.0

    redis_url: str = "redis://localhost:6379/0"

    # LLM provider (Phase 5). OpenAI-compatible HTTP API: works with OpenAI,
    # Ollama (/v1), Groq, OpenRouter, LM Studio, Anthropic's compat endpoint, ...
    # Leave LLM_BASE_URL / LLM_MODEL empty -> agents report "not configured"
    # honestly; nothing is faked. LLM_API_KEY may stay empty for local servers.
    llm_provider: str = "openai-compatible"
    llm_base_url: str = ""
    llm_api_key: str = ""
    llm_model: str = ""
    llm_timeout_seconds: float = 60.0
    # The assistant chat (company-policy chatbot) uses xAI's Grok API, which is
    # OpenAI-compatible. Leave these empty -> the chat reports "not configured"
    # honestly; retrieval and uploads still work. SUBCHAT_LLM_API_KEY lives only
    # in .env and is never sent to the frontend.
    subchat_llm_provider: str = "xai"
    subchat_llm_base_url: str = "https://api.x.ai/v1"
    subchat_llm_api_key: str = ""
    subchat_llm_model: str = "grok-4"
    subchat_llm_timeout_seconds: float = 60.0
    # How many retrieved passages the assistant may ground one answer in.
    subchat_max_context_chunks: int = 8
    # Agent execution: "inline" (dev/tests, asyncio task in-process) or
    # "arq" (durable jobs on Redis via app.workers). Run rows are persisted
    # either way, so queued work is never lost.
    agent_execution_mode: str = "inline"
    agent_max_tool_rounds: int = 12  # computer driving needs several steps
    swarm_max_steps: int = 4
    # Handoff: how many agent-to-agent transfers one conversation may chain
    # before it stops, so two agents cannot pass work back and forth forever.
    handoff_max_depth: int = 3

    storage_backend: str = "local"
    storage_local_dir: str = "./storage_files"
    s3_endpoint_url: str = ""
    s3_bucket: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_region: str = "auto"

    # Embeddings for Company Brain (Phase 6). Separate from the chat LLM so a
    # local Ollama can serve both, or a free embedding API can be used alone.
    # Leave EMBEDDING_BASE_URL / EMBEDDING_MODEL empty -> semantic search is
    # unavailable and reported as such; keyword search still works on real text.
    embedding_provider: str = "openai-compatible"
    embedding_base_url: str = ""
    embedding_api_key: str = ""
    embedding_model: str = ""
    embedding_dimensions: int = 0  # 0 = whatever the provider returns
    embedding_timeout_seconds: float = 60.0

    # Knowledge ingestion limits (real files only; nothing synthesized).
    knowledge_max_upload_bytes: int = 25 * 1024 * 1024
    knowledge_chunk_chars: int = 1200
    knowledge_chunk_overlap: int = 150
    knowledge_embed_batch_size: int = 32
    # Graph extraction is an LLM call per chunk; cap it per document.
    knowledge_graph_max_chunks: int = 40

    # ---------------- Integrations (Phase 7) ----------------
    # Credentials are encrypted at rest with this Fernet key. Leave empty and
    # credential storage is refused (reported honestly); nothing is stored
    # in plaintext as a fallback.
    integrations_encryption_key: str = ""
    # Public base URL of this API; OAuth callbacks are registered as
    # {base}/api/v1/integrations/oauth/{provider}/callback
    integrations_redirect_base_url: str = ""
    # Optional SPA route that receives the OAuth callback result
    # (?provider=...&status=connected|error). When empty, the callback
    # redirects to the JSON result endpoint instead.
    integrations_frontend_redirect_url: str = ""
    integration_oauth_timeout_seconds: float = 30.0
    integration_probe_timeout_seconds: float = 20.0
    integration_oauth_state_ttl_seconds: int = 600

    # Per-vendor OAuth client credentials (Phase 7). One app per vendor serves
    # all of that vendor's products. Attribute names are derived from the
    # vendor key in app.integrations.registry.CREDENTIAL_ENV: google ->
    # google_client_id, google_client_secret, and so on. Empty = that vendor
    # reports "not configured" and its connect endpoints return a precise list
    # of the environment variables still needed.
    google_client_id: str = ""
    google_client_secret: str = ""
    # IANA zone used to interpret calendar tool times that carry no offset
    # (e.g. "2026-12-18 15:00"). Empty = the server's local zone.
    calendar_timezone: str = ""
    slack_client_id: str = ""
    slack_client_secret: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    microsoft_client_id: str = ""
    microsoft_client_secret: str = ""
    # Entra tenant id (not a secret). Empty/"common" = multi-tenant sign-in.
    microsoft_tenant_id: str = ""
    notion_client_id: str = ""
    notion_client_secret: str = ""
    # Notion's OAuth app page lists its own redirect URI; when that differs
    # from {INTEGRATIONS_REDIRECT_BASE_URL}/api/v1/integrations/oauth/notion/callback
    # (e.g. a tunnel or a hosted domain), set it here exactly as registered.
    notion_redirect_uri: str = ""
    atlassian_client_id: str = ""
    atlassian_client_secret: str = ""
    linear_client_id: str = ""
    linear_client_secret: str = ""
    salesforce_client_id: str = ""
    salesforce_client_secret: str = ""
    hubspot_client_id: str = ""
    hubspot_client_secret: str = ""
    vercel_client_id: str = ""
    vercel_client_secret: str = ""

    # ---------------- Analytics (Phase 8) ----------------
    # Token prices are OPTIONAL. When unset, no cost is reported at all —
    # the API returns cost: null with an explanation instead of guessing.
    # When set, any cost is labelled an estimate and never billing data.
    analytics_token_price_input_per_million: float | None = None
    analytics_token_price_output_per_million: float | None = None
    # Upper bound on runs scanned for one report, to keep queries bounded.
    analytics_max_runs_scanned: int = 5000

    # ---------------- Automations (Phase 9) ----------------
    # Loop prevention: an automation-caused chain may not exceed max_depth
    # hops, and automation-caused executions within a window are capped.
    automation_max_depth: int = 3
    automation_max_system_events_per_window: int = 20
    automation_loop_window_seconds: int = 60
    # Retry budget for a failing action step (0 = try exactly once).
    automation_default_max_retries: int = 2
    automation_retry_backoff_seconds: float = 0.5
    # How long a pending approval remains decidable before it expires.
    automation_approval_ttl_seconds: int = 86400
    # Scheduled routines ("Routine" create item): poll cadence and the floor
    # for a rule's interval_seconds, so a bad config can't spin hot.
    automation_schedule_poll_seconds: int = 30
    automation_schedule_min_interval_seconds: int = 60

    # ---------------- Agent computers (Phase 11) ----------------
    # Browser Use Cloud: each agent gets its own cloud browser ("computer").
    # The API key lives ONLY in .env (server-side); it is never sent to the
    # frontend and never logged. Empty key = feature disabled, reported
    # honestly as "not configured" instead of faking a computer.
    browser_use_api_key: str = ""
    browser_use_base_url: str = "https://api.browser-use.com/api/v4"
    # Minutes a provisioned computer runs before the provider stops it
    # (provider max is 240). The full hour-rate is charged upfront and
    # unused time refunded on stop, so prefer stopping idle computers.
    browser_use_timeout_minutes: int = 30
    browser_use_timeout_seconds: float = 30.0
    # Auto-start: when an agent uses a browser tool with no running computer,
    # the backend starts its computer automatically (spending provider
    # credits) — unless the workspace turned this off ("auto_start_computers"
    # in workspace settings, a Manager toggle in the Computer panel). Default
    # on so agents "just work"; auto-stopped at the end of the agent run.
    browser_use_auto_start: bool = True


    # ---------------- Push notifications (mobile approval app) ----------------
    # Risky steps that wait for a Manager are pushed to that Manager's phone.
    # EXPO_ACCESS_TOKEN is optional (needed only when the Expo project has
    # "enhanced security"). FCM needs a service-account JSON file path, kept
    # outside the repo. A webhook device needs no credentials. With nothing
    # configured, notifications are recorded as skipped and reported honestly.
    expo_push_url: str = "https://exp.host/--/api/v2/push/send"
    expo_access_token: str = ""
    fcm_service_account_file: str = ""
    fcm_project_id: str = ""
    push_timeout_seconds: float = 15.0
    # How often the notifier looks for un-notified pending approvals.
    push_poll_seconds: int = 10
    # After this many failed deliveries a notification is no longer retried.
    push_max_attempts: int = 5

    # ---------------- Codebase tool (agents working on this project) ----------------
    # Root folder agents may read/search/edit with the "codebase" tool. Empty =
    # the tool reports "not configured" honestly instead of guessing a folder.
    # Paths are always confined to this root (no '..' escapes, no absolute
    # paths, no symlink out of it).
    codebase_root: str = ""
    # Folders and file types skipped by list/search/read, so an agent never
    # walks .git, a virtualenv or a dependency tree.
    codebase_ignore_dirs: str = ".git,.venv,venv,node_modules,__pycache__,.pytest_cache,dist,build,.mypy_cache,.ruff_cache,storage_files"
    # Max characters returned by one read (the rest is reported as truncated).
    codebase_max_read_chars: int = 20000
    # Max files matched by one search call.
    codebase_max_search_results: int = 50

    # ---------------- Run-check tool (verifying a fix) ----------------
    # Named checks an agent may run with the "run_check" tool. The agent only
    # picks a NAME; the command comes from here, defined by the operator, so a
    # model can never invent a command line. JSON object:
    #   {"lint": {"command": ["python", "-m", "ruff", "check", "."],
    #             "cwd": ""}}                 cwd = folder under CODEBASE_ROOT
    # "command" is a list (preferred) or a string run through the shell.
    # Empty = the tool reports "not configured" and lists nothing to run.
    run_check_commands: str = ""
    # Kill a check after this many seconds (a hanging test must not block a run).
    run_check_timeout_seconds: float = 120.0
    # How much combined output is returned (the rest is reported as truncated).
    run_check_max_output_chars: int = 8000


@lru_cache
def get_settings() -> Settings:
    return Settings()
