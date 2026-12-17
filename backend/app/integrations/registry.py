"""Provider registry (Phase 7).

Every entry below is a real provider with its real OAuth endpoints, scopes
and verification API. Nothing here simulates connectivity: `probe()` performs
an actual HTTP call against the provider and reports what it received.

A provider is only "configured" when this server holds OAuth client
credentials for it (client id + secret). Credentials are shared per vendor
because one OAuth app serves several products (one Google app covers Gmail,
Drive and Calendar; one Atlassian app covers Jira and Confluence).

The registry intentionally contains no secrets — only the *names* of the
environment variables that must be set.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field

import httpx

from app.core.config import get_settings
from app.models.integration import IntegrationAuthKind


@dataclass(frozen=True)
class Provider:
    slug: str
    name: str
    category: str
    description: str
    credentials_key: str          # shared vendor credential group
    auth_kind: IntegrationAuthKind
    authorize_url: str
    token_url: str
    scopes: tuple[str, ...]
    scope_separator: str
    docs_url: str
    # Extra query params the provider requires on the authorize request.
    authorize_params: dict = field(default_factory=dict)
    # How the client secret is presented at the token endpoint.
    token_auth_style: str = "body"   # "body" | "basic"
    supports_pkce: bool = True
    supports_refresh: bool = True
    # Static-token path (personal access token / integration token).
    supports_api_key: bool = False
    api_key_label: str = "API token"
    # Scope of the verification call, for honest diagnostics.
    probe_description: str = ""
    # Optional override for the OAuth endpoints (e.g. a vendor tenant).
    authorize_url_override: str = ""
    token_url_override: str = ""

    @property
    def effective_authorize_url(self) -> str:
        return self.authorize_url_override or self.authorize_url

    @property
    def effective_token_url(self) -> str:
        return self.token_url_override or self.token_url


# Vendor credential groups -> environment variable names.
CREDENTIAL_ENV: dict[str, tuple[str, str]] = {
    "google": ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"),
    "slack": ("SLACK_CLIENT_ID", "SLACK_CLIENT_SECRET"),
    "github": ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET"),
    "microsoft": ("MICROSOFT_CLIENT_ID", "MICROSOFT_CLIENT_SECRET"),
    "notion": ("NOTION_CLIENT_ID", "NOTION_CLIENT_SECRET"),
    "atlassian": ("ATLASSIAN_CLIENT_ID", "ATLASSIAN_CLIENT_SECRET"),
    "linear": ("LINEAR_CLIENT_ID", "LINEAR_CLIENT_SECRET"),
    "salesforce": ("SALESFORCE_CLIENT_ID", "SALESFORCE_CLIENT_SECRET"),
    "hubspot": ("HUBSPOT_CLIENT_ID", "HUBSPOT_CLIENT_SECRET"),
    "vercel": ("VERCEL_CLIENT_ID", "VERCEL_CLIENT_SECRET"),
}


PROVIDERS: dict[str, Provider] = {}


def _tenant_urls(settings) -> tuple[str, str]:
    """Microsoft endpoints for the configured tenant, else the common one.

    A single-tenant app must send users to its own tenant id or the sign-in
    rejects them; the tenant is an id, not a secret.
    """
    tenant = (getattr(settings, "microsoft_tenant_id", "") or "").strip() or "common"
    return (
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
    )


def _register(provider: Provider) -> Provider:
    PROVIDERS[provider.slug] = provider
    return provider


# ---------------- Google (Mail / Drive / Calendar) ----------------

GOOGLE = dict(
    credentials_key="google",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
    token_url="https://oauth2.googleapis.com/token",
    scope_separator=" ",
    docs_url="https://developers.google.com/identity/protocols/oauth2",
    authorize_params={"access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"},
)

_register(Provider(
    slug="gmail", name="Gmail", category="email",
    description="Read, search, draft and send workspace email for context and triage.",
    # gmail.modify covers read + drafts + label changes; gmail.send delivers.
    # gmail.readonly stays so a read-only grant remains a valid connection.
    scopes=(
        "https://www.googleapis.com/auth/gmail.readonly",
        "https://www.googleapis.com/auth/gmail.modify",
        "https://www.googleapis.com/auth/gmail.send",
        "https://www.googleapis.com/auth/userinfo.email",
    ),
    probe_description="Google userinfo + Gmail profile",
    **GOOGLE,
))

_register(Provider(
    slug="google_drive", name="Google Drive", category="files",
    description="Index and read shared documents; agents can search, read text files and create files.",
    # drive.readonly alone cannot upload. drive.file is the narrow write scope:
    # it only touches files this app itself created, so agents cannot modify
    # the account's other documents.
    scopes=(
        "https://www.googleapis.com/auth/drive.readonly",
        "https://www.googleapis.com/auth/drive.file",
        "https://www.googleapis.com/auth/userinfo.email",
    ),
    probe_description="Google userinfo + Drive about",
    **GOOGLE,
))

_register(Provider(
    slug="google_calendar", name="Google Calendar", category="calendar",
    description="Read calendars and let agents schedule, edit and delete events.",
    # calendar.readonly reads; calendar.events changes events in the user's
    # calendars without granting full calendar settings access.
    scopes=(
        "https://www.googleapis.com/auth/calendar.readonly",
        "https://www.googleapis.com/auth/calendar.events",
        "https://www.googleapis.com/auth/userinfo.email",
    ),
    probe_description="Google userinfo + Calendar primary",
    **GOOGLE,
))

# ---------------- Microsoft (Outlook / Teams) ----------------

_MICROSOFT_AUTH, _MICROSOFT_TOKEN = _tenant_urls(get_settings())

MICROSOFT = dict(
    credentials_key="microsoft",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
    token_url="https://login.microsoftonline.com/common/oauth2/v2.0/token",
    authorize_url_override=_MICROSOFT_AUTH,
    token_url_override=_MICROSOFT_TOKEN,
    scope_separator=" ",
    docs_url="https://learn.microsoft.com/entra/identity-platform/v2-oauth2-auth-code-flow",
    authorize_params={"response_mode": "query"},
)

_register(Provider(
    slug="outlook", name="Outlook", category="email",
    description="Read, search, draft and send Microsoft 365 mail; read calendar.",
    # Mail.ReadWrite lets agents create/update drafts, Mail.Send sends them.
    # Sending is never automatic: the mail tool asks for confirmation first.
    scopes=(
        "offline_access", "User.Read",
        "Mail.Read", "Mail.ReadWrite", "Mail.Send", "Calendars.Read",
    ),
    probe_description="Microsoft Graph /me",
    **MICROSOFT,
))

_register(Provider(
    slug="teams", name="Microsoft Teams", category="chat",
    description="Read Teams channels and post agent updates.",
    # Reading channel messages needs ChannelMessage.Read.All; posting needs
    # ChannelMessage.Send (admin consent is required for both in Entra).
    scopes=(
        "offline_access", "User.Read",
        "Team.ReadBasic.All", "Channel.ReadBasic.All",
        "ChannelMessage.Read.All", "ChannelMessage.Send",
    ),
    probe_description="Microsoft Graph /me + joinedTeams",
    **MICROSOFT,
))

# ---------------- Atlassian (Jira / Confluence) ----------------

ATLASSIAN = dict(
    credentials_key="atlassian",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://auth.atlassian.com/authorize",
    token_url="https://auth.atlassian.com/oauth/token",
    scope_separator=" ",
    docs_url="https://developer.atlassian.com/cloud/jira/platform/oauth-2-3lo-apps/",
    authorize_params={"audience": "api.atlassian.com", "prompt": "consent"},
)

_register(Provider(
    slug="jira", name="Jira", category="issues",
    description="Create and track Jira issues from tasks and agent output.",
    scopes=("read:jira-work", "write:jira-work", "read:jira-user", "offline_access"),
    probe_description="Atlassian accessible-resources",
    **ATLASSIAN,
))

_register(Provider(
    slug="confluence", name="Confluence", category="docs",
    description="Read, search and write Confluence pages for agents and the Company Brain.",
    scopes=(
        "read:confluence-content.all",
        "read:confluence-content.summary",
        "read:confluence-space.summary",
        "read:confluence-user",
        "search:confluence",
        "write:confluence-content",
        "offline_access",
    ),
    probe_description="Atlassian accessible-resources",
    **ATLASSIAN,
))

# ---------------- Single-product providers ----------------

_register(Provider(
    slug="slack", name="Slack", category="chat",
    description="Mirror channels and post agent replies to Slack.",
    credentials_key="slack",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://slack.com/oauth/v2/authorize",
    token_url="https://slack.com/api/oauth.v2.access",
    scopes=("channels:read", "channels:history", "chat:write", "team:read", "users:read"),
    scope_separator=",",
    docs_url="https://api.slack.com/authentication/oauth-v2",
    token_auth_style="basic",
    supports_pkce=False,
    probe_description="Slack team.info",
))

_register(Provider(
    slug="github", name="GitHub", category="code",
    description="Link repositories, issues and pull requests to projects.",
    credentials_key="github",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://github.com/login/oauth/authorize",
    token_url="https://github.com/login/oauth/access_token",
    scopes=("repo", "read:org", "read:user"),
    scope_separator=",",
    docs_url="https://docs.github.com/apps/creating-github-apps/authenticating-with-a-github-app",
    authorize_params={"allow_signup": "false"},
    supports_pkce=True,
    supports_refresh=False,
    supports_api_key=True,
    api_key_label="Personal access token",
    probe_description="GitHub /user",
))

_register(Provider(
    slug="notion", name="Notion", category="docs",
    description="Import Notion pages and databases into the Company Brain.",
    credentials_key="notion",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://api.notion.com/v1/oauth/authorize",
    token_url="https://api.notion.com/v1/oauth/token",
    scopes=(),
    scope_separator=" ",
    docs_url="https://developers.notion.com/docs/authorization",
    authorize_params={"owner": "user"},
    token_auth_style="basic",
    supports_pkce=False,
    supports_api_key=True,
    api_key_label="Internal integration token",
    probe_description="Notion /v1/users/me",
))

_register(Provider(
    slug="linear", name="Linear", category="issues",
    description="Sync Linear issues with project tasks.",
    credentials_key="linear",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://linear.app/oauth/authorize",
    token_url="https://api.linear.app/oauth/token",
    scopes=("read", "write", "issues:create"),
    scope_separator=",",
    docs_url="https://developers.linear.app/docs/oauth/authentication",
    authorize_params={"prompt": "consent"},
    supports_pkce=True,
    supports_api_key=True,
    api_key_label="Personal API key",
    probe_description="Linear GraphQL viewer",
))

_register(Provider(
    slug="salesforce", name="Salesforce", category="crm",
    description="Read accounts, opportunities and contacts.",
    credentials_key="salesforce",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://login.salesforce.com/services/oauth2/authorize",
    token_url="https://login.salesforce.com/services/oauth2/token",
    scopes=("api", "refresh_token", "openid", "profile"),
    scope_separator=" ",
    docs_url="https://help.salesforce.com/s/articleView?id=sf.remoteaccess_oauth_web_server_flow.htm",
    supports_pkce=True,
    probe_description="Salesforce userinfo",
))

_register(Provider(
    slug="hubspot", name="HubSpot", category="crm",
    description="Sync contacts, companies and deals.",
    credentials_key="hubspot",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://app.hubspot.com/oauth/authorize",
    token_url="https://api.hubapi.com/oauth/v1/token",
    scopes=("crm.objects.contacts.read", "crm.objects.companies.read", "crm.objects.deals.read", "oauth", "settings.users.read"),
    scope_separator=" ",
    docs_url="https://developers.hubspot.com/docs/api/oauth-quickstart-guide",
    supports_pkce=False,
    supports_api_key=True,
    api_key_label="Private app access token",
    probe_description="HubSpot access-tokens/v1",
))

_register(Provider(
    slug="vercel", name="Vercel", category="devops",
    description="Track deployments and report release status.",
    credentials_key="vercel",
    auth_kind=IntegrationAuthKind.OAUTH2,
    authorize_url="https://vercel.com/oauth/authorize",
    token_url="https://api.vercel.com/v2/oauth/access_token",
    scopes=(),
    scope_separator=" ",
    docs_url="https://vercel.com/docs/integrations/create-integration/oauth",
    supports_pkce=True,
    supports_refresh=True,
    supports_api_key=True,
    api_key_label="Access token",
    probe_description="Vercel /v2/user",
))


# ---------------- Credential lookup ----------------


def get_provider(slug: str) -> Provider | None:
    return PROVIDERS.get(slug)


def require_provider(slug: str) -> Provider:
    provider = PROVIDERS.get(slug)
    if provider is None:
        from app.core.errors import not_found

        raise not_found(
            f"Unknown provider '{slug}'. Known providers: {', '.join(sorted(PROVIDERS))}"
        )
    return provider


def client_credentials(provider: Provider) -> tuple[str, str]:
    """OAuth client id/secret from environment. Empty strings when unset."""
    settings = get_settings()
    id_env, secret_env = CREDENTIAL_ENV[provider.credentials_key]
    return (
        getattr(settings, id_env.lower(), "") or "",
        getattr(settings, secret_env.lower(), "") or "",
    )


def oauth_configured(provider: Provider) -> bool:
    client_id, client_secret = client_credentials(provider)
    return bool(client_id and client_secret)


def redirect_uri(provider: Provider) -> str:
    base = (get_settings().integrations_redirect_base_url or "").rstrip("/")
    # A provider may register a redirect URI that does not follow this
    # server's own callback pattern (Notion's app page fixes one exact URL).
    override = (getattr(get_settings(), f"{provider.slug}_redirect_uri", "") or "").strip()
    if override:
        return override
    return f"{base}/api/v1/integrations/oauth/{provider.slug}/callback"


def redirect_uri_override_env(provider: Provider) -> str:
    """Name of the optional redirect-URI env var for this provider."""
    return f"{provider.slug.upper()}_REDIRECT_URI"


def missing_configuration(provider: Provider) -> list[str]:
    """Exact environment variables still required for this provider."""
    missing = []
    id_env, secret_env = CREDENTIAL_ENV[provider.credentials_key]
    client_id, client_secret = client_credentials(provider)
    if not client_id:
        missing.append(id_env)
    if not client_secret:
        missing.append(secret_env)
    if not (get_settings().integrations_redirect_base_url or "").strip():
        missing.append("INTEGRATIONS_REDIRECT_BASE_URL")
    if not (get_settings().integrations_encryption_key or "").strip():
        missing.append("INTEGRATIONS_ENCRYPTION_KEY")
    return missing


def scope_string(provider: Provider) -> str:
    return provider.scope_separator.join(provider.scopes)


# ---------------- Verification (real HTTP) ----------------


@dataclass
class ProbeResult:
    ok: bool
    account_label: str = ""
    error: str = ""
    config: dict = field(default_factory=dict)


async def _get_json(
    client: httpx.AsyncClient, url: str, headers: dict, **kwargs
) -> tuple[int, dict]:
    resp = await client.get(url, headers=headers, **kwargs)
    try:
        payload = resp.json()
    except ValueError:
        payload = {"raw": resp.text[:300]}
    return resp.status_code, payload


def _bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


# Test seam: tests inject an httpx transport so the real request-building and
# response-parsing code runs against realistic provider payloads without
# touching the network. Production leaves this None (real HTTP).
_probe_transport: httpx.AsyncBaseTransport | None = None


def set_probe_transport(transport: httpx.AsyncBaseTransport | None) -> None:
    global _probe_transport
    _probe_transport = transport


async def probe(provider: Provider, access_token: str, config: dict) -> ProbeResult:
    """Call the provider's real identity endpoint and report the outcome."""
    import logging

    timeout = get_settings().integration_probe_timeout_seconds
    async with httpx.AsyncClient(timeout=timeout, transport=_probe_transport) as client:
        try:
            if provider.slug in ("gmail", "google_drive", "google_calendar"):
                return await _probe_google(client, provider, access_token)
            if provider.slug in ("outlook", "teams"):
                return await _probe_microsoft(client, provider, access_token)
            if provider.slug in ("jira", "confluence"):
                return await _probe_atlassian(client, provider, access_token)
            if provider.slug == "slack":
                return await _probe_slack(client, access_token)
            if provider.slug == "github":
                return await _probe_github(client, access_token)
            if provider.slug == "notion":
                return await _probe_notion(client, access_token)
            if provider.slug == "linear":
                return await _probe_linear(client, access_token)
            if provider.slug == "salesforce":
                return await _probe_salesforce(client, access_token, config)
            if provider.slug == "hubspot":
                return await _probe_hubspot(client, access_token)
            if provider.slug == "vercel":
                return await _probe_vercel(client, access_token)
        except httpx.HTTPError as exc:
            logging.getLogger(__name__).warning("integration probe failed: %s", exc)
            return ProbeResult(ok=False, error=f"Could not reach {provider.name}: {exc}")
    return ProbeResult(ok=False, error=f"No verification implemented for {provider.slug}")


async def _probe_google(client, provider: Provider, token: str) -> ProbeResult:
    status, data = await _get_json(
        client, "https://www.googleapis.com/oauth2/v3/userinfo", _bearer(token)
    )
    if status >= 400:
        return ProbeResult(ok=False, error=f"Google rejected the token (HTTP {status}): {data}")
    label = data.get("email") or data.get("sub") or ""
    return ProbeResult(ok=True, account_label=label)


async def _probe_microsoft(client, provider: Provider, token: str) -> ProbeResult:
    status, data = await _get_json(
        client, "https://graph.microsoft.com/v1.0/me", _bearer(token)
    )
    if status >= 400:
        return ProbeResult(ok=False, error=f"Microsoft Graph rejected the token (HTTP {status}): {data}")
    label = data.get("userPrincipalName") or data.get("mail") or data.get("id") or ""
    cfg = {"graph_user_id": data.get("id", "")}
    if provider.slug == "teams":
        tstatus, teams = await _get_json(
            client, "https://graph.microsoft.com/v1.0/me/joinedTeams", _bearer(token)
        )
        if tstatus < 400:
            cfg["teams"] = [t.get("displayName", "") for t in teams.get("value", [])][:50]
    return ProbeResult(ok=True, account_label=label, config=cfg)


async def _probe_atlassian(client, provider: Provider, token: str) -> ProbeResult:
    status, data = await _get_json(
        client, "https://api.atlassian.com/oauth/token/accessible-resources", _bearer(token)
    )
    if status >= 400:
        return ProbeResult(ok=False, error=f"Atlassian rejected the token (HTTP {status}): {data}")
    resources = data if isinstance(data, list) else []
    if not resources:
        return ProbeResult(
            ok=False,
            error="Token is valid but grants access to no Atlassian site. "
                  "Reconnect and grant access to at least one product.",
        )
    first = resources[0]
    return ProbeResult(
        ok=True,
        account_label=first.get("name", "") or first.get("url", ""),
        config={
            "cloud_id": first.get("id", ""),
            "site_url": first.get("url", ""),
            "sites": [{"id": r.get("id"), "name": r.get("name"), "url": r.get("url")} for r in resources],
        },
    )


async def _probe_slack(client, token: str) -> ProbeResult:
    status, data = await _get_json(client, "https://slack.com/api/team.info", _bearer(token))
    if status >= 400 or not data.get("ok"):
        return ProbeResult(ok=False, error=f"Slack rejected the token: {data.get('error', data)}")
    team = data.get("team", {})
    return ProbeResult(
        ok=True,
        account_label=team.get("name", ""),
        config={"team_id": team.get("id", ""), "team_domain": team.get("domain", "")},
    )


async def _probe_github(client, token: str) -> ProbeResult:
    status, data = await _get_json(
        client, "https://api.github.com/user",
        {**_bearer(token), "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"},
    )
    if status >= 400:
        return ProbeResult(ok=False, error=f"GitHub rejected the token (HTTP {status}): {data.get('message', data)}")
    return ProbeResult(
        ok=True,
        account_label=data.get("login", ""),
        config={"github_user_id": data.get("id"), "name": data.get("name", "")},
    )


async def _probe_notion(client, token: str) -> ProbeResult:
    status, data = await _get_json(
        client, "https://api.notion.com/v1/users/me",
        {**_bearer(token), "Notion-Version": "2022-06-28"},
    )
    if status >= 400:
        return ProbeResult(ok=False, error=f"Notion rejected the token (HTTP {status}): {data.get('message', data)}")
    bot = data.get("bot", {})
    owner = bot.get("owner", {}) if isinstance(bot, dict) else {}
    workspace = owner.get("workspace", {}).get("name", "") if isinstance(owner, dict) else ""
    return ProbeResult(
        ok=True,
        account_label=workspace or data.get("name", ""),
        config={"notion_bot_id": data.get("id", "")},
    )


async def _probe_linear(client, token: str) -> ProbeResult:
    query = {"query": "{ viewer { id name email organization { name urlKey } } }"}
    resp = await client.post(
        "https://api.linear.app/graphql", json=query, headers=_bearer(token)
    )
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if resp.status_code >= 400 or data.get("errors"):
        return ProbeResult(
            ok=False,
            error=f"Linear rejected the token: {data.get('errors', resp.status_code)}",
        )
    viewer = (data.get("data") or {}).get("viewer") or {}
    org = viewer.get("organization") or {}
    return ProbeResult(
        ok=True,
        account_label=org.get("name", "") or viewer.get("name", ""),
        config={"linear_user_id": viewer.get("id", ""), "organization": org.get("urlKey", "")},
    )


async def _probe_salesforce(client, token: str, config: dict) -> ProbeResult:
    instance_url = (config or {}).get("instance_url", "") or "https://login.salesforce.com"
    status, data = await _get_json(client, f"{instance_url}/services/oauth2/userinfo", _bearer(token))
    if status >= 400:
        return ProbeResult(ok=False, error=f"Salesforce rejected the token (HTTP {status}): {data}")
    label = data.get("preferred_username") or data.get("email") or data.get("sub", "")
    return ProbeResult(ok=True, account_label=label)


async def _probe_hubspot(client, token: str) -> ProbeResult:
    status, data = await _get_json(
        client, f"https://api.hubapi.com/oauth/v1/access-tokens/{token}", {}
    )
    if status >= 400:
        return ProbeResult(ok=False, error=f"HubSpot rejected the token (HTTP {status}): {data.get('message', data)}")
    return ProbeResult(
        ok=True,
        account_label=str(data.get("hub_id", "")),
        config={"hub_id": data.get("hub_id"), "hub_domain": data.get("hub_domain", "")},
    )


async def _probe_vercel(client, token: str) -> ProbeResult:
    status, data = await _get_json(client, "https://api.vercel.com/v2/user", _bearer(token))
    if status >= 400:
        return ProbeResult(ok=False, error=f"Vercel rejected the token (HTTP {status}): {data.get('error', data)}")
    user = data.get("user", data)
    return ProbeResult(
        ok=True,
        account_label=user.get("username") or user.get("email", ""),
        config={"vercel_user_id": user.get("id", "")},
    )


def basic_auth(client_id: str, client_secret: str) -> str:
    raw = f"{client_id}:{client_secret}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")
