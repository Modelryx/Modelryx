import ipaddress
import re
from email.utils import parseaddr
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ProviderAvailability = Literal["available", "not_configured", "blocked"]


def _provider_origin(url: str, *, origin_only: bool = False) -> str | None:
    if any(char.isspace() or ord(char) < 32 or char == "\\" for char in url):
        return None
    try:
        parts = urlsplit(url)
        host = parts.hostname
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme not in {"http", "https"}
        or not host
        or not re.fullmatch(r"[a-z0-9._:-]+", host)
        or port == 0
        or parts.username is not None
        or parts.password is not None
        or "?" in url
        or "#" in url
        or (origin_only and parts.path not in {"", "/"})
    ):
        return None
    authority = f"[{host}]" if ":" in host else host
    expected_netloc = f"{authority}:{port}" if port is not None else authority
    if parts.netloc.lower() != expected_netloc:
        return None
    default_port = 443 if parts.scheme == "https" else 80
    return f"{parts.scheme}://{authority}:{port or default_port}"


_DEFAULT_PORTS = {"http": 80, "https": 443}


def worker_origin(url: str | None) -> str | None:
    """Normalize a worker URL to ``scheme://host:port`` so keys bind to one destination."""
    if not url:
        return None
    try:
        parts = urlsplit(url.strip())
        scheme = parts.scheme.lower()
        host = parts.hostname
        port = parts.port or _DEFAULT_PORTS.get(scheme)
    except ValueError:
        return None
    if scheme not in _DEFAULT_PORTS or not host or port is None:
        return None
    if ":" in host:
        host = f"[{host}]"
    return f"{scheme}://{host.lower()}:{port}"


def _present(value: str | None) -> str | None:
    return value if value and value.strip() else None


def resolve_worker_key(settings, url: str | None) -> str | None:
    """The key the server presents to the worker at ``url``.

    Dedicated keys bind to one worker origin; the legacy shared key is the fallback. Accepts any
    settings-like object so lightweight test doubles work too.
    """
    origin = worker_origin(url)
    if origin is not None:
        for configured, key in (getattr(settings, "cad_worker_keys", None) or {}).items():
            if worker_origin(configured) == origin and _present(key):
                return key
        step_key = _present(getattr(settings, "step_worker_key", None))
        step_url = getattr(settings, "step_worker_url", None)
        if step_key and origin == worker_origin(step_url):
            return step_key
    return _present(getattr(settings, "internal_worker_key", None))


def resolve_heartbeat_keys(settings, worker_type: str) -> list[str]:
    """Keys accepted on heartbeats for ``worker_type``, the shared key last."""
    wanted = worker_type.strip().upper()
    keys: list[str] = []
    for configured, value in (getattr(settings, "worker_heartbeat_keys", None) or {}).items():
        if configured.strip().upper() == wanted:
            keys.extend([value] if isinstance(value, str) else value)
    step_heartbeat_key = _present(getattr(settings, "step_heartbeat_key", None))
    if wanted == "STEP" and step_heartbeat_key:
        keys.append(step_heartbeat_key)
    shared = _present(getattr(settings, "internal_worker_key", None))
    if shared:
        keys.append(shared)
    return [key for key in keys if _present(key)]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="MODELRYX_", env_file=".env", extra="ignore")

    app_name: str = "Modelryx API"
    environment: Literal["development", "test", "production"] = "development"
    database_url: str = "postgresql://modelryx:modelryx@localhost:5432/modelryx"
    # Connection pool sizing; see docs/operations/database.md#connection-pools. Pool size and
    # overflow are derived per process from the budget below unless set explicitly.
    database_pool_size: int | None = Field(default=None, ge=1, le=500)
    database_max_overflow: int | None = Field(default=None, ge=0, le=500)
    # Connections all Modelryx processes together may open. The PostgreSQL default is 100;
    # the rest is left for migrations, backups, reconcile runs and admin sessions.
    database_max_connections: int = Field(default=80, ge=10, le=10_000)
    # How many API processes (uvicorn workers across all API replicas) and general worker
    # replicas share the budget. API processes default to WEB_CONCURRENCY when it is set.
    api_processes: int | None = Field(default=None, ge=1, le=256)
    general_worker_replicas: int = Field(default=1, ge=0, le=256)
    # Which pool plan this process uses. Entry points set it; the API is the default.
    process_role: Literal["api", "general-worker", "tool"] = "api"
    database_pool_timeout: int = 30
    database_pool_recycle: int = 3600
    # "local" keeps objects under storage_root; "s3" uses an existing private bucket
    # (requires the s3 extra and a host-local work_root).
    storage_backend: Literal["local", "s3"] = "local"
    storage_root: Path = Path("data/objects")
    s3_bucket: str = ""
    s3_prefix: str = ""
    s3_endpoint_url: str | None = None
    s3_region: str | None = None
    s3_addressing_style: Literal["auto", "path", "virtual"] = "auto"
    # Host-local scratch for resumable uploads and derived caches. Defaults to a
    # hidden directory inside a local object store.
    work_root: Path | None = None
    jwt_secret: str = "change-this-development-secret"
    jwt_issuer: str = "modelryx"
    # Lifetime of bearer tokens from a plain /auth/login (scripts and API clients).
    jwt_expiry_minutes: int = 60
    # Browser sessions (docs/security/browser-sessions.md): the web app keeps a short-lived
    # access token in memory and renews it with an HttpOnly refresh cookie.
    session_access_token_minutes: int = Field(default=15, ge=1, le=60)
    session_idle_hours: int = Field(default=8, ge=1, le=24 * 30)
    session_max_days: int = Field(default=7, ge=1, le=90)
    # None sends a Secure cookie when the request reached the API over HTTPS (directly or via
    # a trusted proxy's X-Forwarded-Proto). Set true behind TLS that the API cannot see.
    session_cookie_secure: bool | None = None
    # "strict" works when the web app and API share a site (same host name, any port).
    # Use "none" (requires HTTPS) only when they are on different sites.
    session_cookie_samesite: Literal["strict", "lax", "none"] = "strict"
    bootstrap_admin_username: str = "admin"
    bootstrap_admin_password: str = "change-this-admin-password"
    bootstrap_admin_display_name: str = "Modelryx Administrator"
    cors_origins: list[str] = ["http://localhost:5173"]
    # The address people open the web app at, for links in emails and webhook calls. Without it
    # they have no links.
    web_url: str = ""
    # Mail server for notification emails; see docs/operations/notifications.md. No host: no emails.
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65535)
    # starttls (usually port 587), tls (usually 465) or none (a mail server in the same network).
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    smtp_username: str = ""
    smtp_password: str = ""
    # The sender: an address, or a name and an address such as "Modelryx <cad@example.com>".
    smtp_from: str = ""
    smtp_timeout_seconds: int = Field(default=20, ge=1, le=60)
    # Modelryx MCP server (L3): read-only tools for MCP clients under each user's permissions,
    # at /api/v1/mcp with personal MCP tokens. Off until an administrator turns it on.
    mcp_enabled: bool = False
    mcp_token_default_days: int = Field(default=90, ge=1, le=365)
    mcp_token_max_days: int = Field(default=365, ge=1, le=3650)
    mcp_max_tokens_per_user: int = Field(default=10, ge=1, le=100)
    # Reverse proxies (IP addresses or CIDR ranges) whose X-Forwarded-For header is trusted
    # to name the real client. Empty means the TCP peer address is the client.
    trusted_proxies: list[str] = Field(default_factory=list)
    # Sign-in throttling; see docs/security/README.md.
    login_window_minutes: int = Field(default=15, ge=1, le=24 * 60)
    login_max_failures_per_ip: int = Field(default=30, ge=1)
    login_max_failures_per_account_and_ip: int = Field(default=5, ge=1)
    login_account_lock_failures: int = Field(default=10, ge=1)
    login_lockout_minutes: int = Field(default=15, ge=1, le=24 * 60)
    login_known_client_days: int = Field(default=30, ge=0, le=365)
    log_level: str = "INFO"
    max_upload_bytes: int = 2 * 1024 * 1024 * 1024
    max_assembly_upload_bytes: int = 20 * 1024 * 1024 * 1024
    upload_expiry_seconds: int = 3600
    checkout_expiry_seconds: int = 8 * 60 * 60
    checkout_expiry_warning_seconds: int = 60 * 60
    orphan_grace_seconds: int = 86400
    converter_version: str = "modelryx-cad-1"
    converter_timeout_seconds: int = 1800
    # External CAD workers (IV-06, IV-07): how long a job waits for a worker whose /ready says it
    # is starting or unavailable before it fails, and how soon a job retries when every one of the
    # worker's advertised maxConcurrentJobs slots is in use. Waiting does not use an attempt.
    external_worker_ready_wait_seconds: int = Field(default=900, ge=0, le=86_400)
    external_worker_busy_retry_seconds: int = Field(default=10, ge=1, le=600)
    server_url: str = "http://localhost:8000"
    cad_analyzer_url: str | None = None
    cad_worker_url: str | None = None
    cad_preprocessor_url: str | None = None
    freecad_preprocessor_url: str | None = None
    step_worker_url: str = "http://localhost:8080"
    freecad_worker_url: str | None = None
    # Legacy shared worker key. While set, it is still sent to workers that have no
    # dedicated key and still accepted for heartbeats. Remove it once every worker has
    # its own credentials (docs/security/worker-security.md).
    internal_worker_key: str | None = None
    # Key the server presents to the STEP worker.
    step_worker_key: str | None = None
    # Keys the server presents to other CAD workers, keyed by worker origin
    # (scheme://host:port). JSON in the environment.
    cad_worker_keys: dict[str, str] = Field(default_factory=dict)
    # Keys workers present on heartbeats, keyed by worker type (STEP, INVENTOR, ...).
    # Each value is one key or a list of keys, so a key can be rotated with overlap.
    worker_heartbeat_keys: dict[str, str | list[str]] = Field(default_factory=dict)
    # Heartbeat key for the STEP worker; merged into worker_heartbeat_keys as STEP.
    step_heartbeat_key: str | None = None
    max_preview_package_bytes: int = 2 * 1024 * 1024 * 1024
    max_preview_glb_bytes: int = 1024 * 1024 * 1024
    max_preview_bom_bytes: int = 64 * 1024 * 1024
    max_image_preview_bytes: int = 50 * 1024 * 1024
    max_pdf_preview_bytes: int = 50 * 1024 * 1024
    max_preview_nodes: int = 100_000
    max_preview_triangles: int = 5_000_000
    worker_poll_seconds: float = 2.0
    processing_worker_role: Literal["general"] = "general"
    # Processing jobs and staging commits one general worker process runs at the same time.
    # Each slot holds one database connection while it works; claims use SKIP LOCKED, so several
    # general worker replicas can share the queue.
    general_worker_concurrency: int = Field(default=2, ge=1, le=32)
    # Knowledge index refreshes run in their own lane so slow AI providers do not hold up
    # processing jobs. 0 leaves refreshes to other replicas.
    general_worker_refresh_concurrency: int = Field(default=1, ge=0, le=8)
    worker_heartbeat_timeout_seconds: int = 30
    maintenance_cleanup_seconds: float = 300.0
    processing_stale_seconds: int = 3600
    # Controlled CAD editing (FreeCAD, Inventor and AutoCAD workers). On by default; it is offered
    # only for files a registered worker advertises editing for. False switches every route off.
    cad_editing_enabled: bool = True
    cad_session_expiry_seconds: int = 2 * 60 * 60
    # New parts built from a form are deleted after this time if nobody checked them in.
    part_draft_expiry_seconds: int = 7 * 24 * 60 * 60
    cad_session_max_bytes: int = 2 * 1024 * 1024 * 1024
    ai_gateway_base_url: str | None = None
    ai_gateway_api_key: str | None = None
    ai_chat_provider: Literal["openai_compatible", "openai", "anthropic", "gemini"] = (
        "openai_compatible"
    )
    ai_chat_base_url: str | None = None
    ai_chat_api_key: str | None = None
    ai_chat_model: str = ""
    ai_chat_allowed_origins: list[str] | None = None
    ai_chat_max_output_tokens: int = Field(default=4096, ge=1, le=65536)
    # Thinking effort for AI search interpretation on models that support it (Claude). Search
    # requests are short and well specified, so "low" keeps them fast; "default" sends none.
    ai_search_effort: Literal["low", "medium", "high", "default"] = "low"
    # Read-only tool calling is on by default; it only runs once a chat provider is
    # configured and allowed. Set false to keep the deterministic assistant only.
    ai_tool_calling_enabled: bool = True
    # Forced tool use (tool_choice any/tool). "auto" decides from the model name: newer Claude
    # models reject it, so they get tool_choice auto plus an instruction to call a tool.
    ai_chat_forced_tool_choice: Literal["auto", "always", "never"] = "auto"
    ai_tool_max_calls: int = Field(default=6, ge=1, le=12)
    ai_tool_max_rounds: int = Field(default=4, ge=1, le=6)
    ai_tool_timeout_seconds: int = Field(default=30, ge=1, le=120)
    # AI-11: warn when a cited statement in a model answer (part number, value with a unit,
    # revision, lifecycle state) is not found in the evidence it cites. The check itself is
    # always recorded with the message.
    ai_citation_warnings_enabled: bool = True
    # L1: one extra model call checks the cited statements the rule check above cannot
    # (counts, comparisons, materials, free text) against the evidence they cite.
    ai_claim_verifier_enabled: bool = True
    # L1: before the first model turn, retrieve published knowledge (procedures, standards,
    # known issues, best practices, change records, engineering documents) that matches the
    # question and give it to the model as citable evidence.
    ai_knowledge_grounding_enabled: bool = True
    ai_knowledge_grounding_limit: int = Field(default=3, ge=1, le=8)
    # S8: stream answer text from the chat provider to Ask Modelryx as it is written. Set
    # false for a gateway that cannot stream; progress and the final answer still stream.
    ai_chat_streaming_enabled: bool = True
    # S10 / M9: Ask Modelryx shows a Preview label until every pilot release gate passes
    # (scripts/check_ai_pilot_gates.py reports the stage to use). Set general only then.
    ai_release_stage: Literal["preview", "general"] = "preview"
    # AI-09: embeddings come from an OpenAI-compatible endpoint (the AI gateway by default),
    # Voyage AI, the Gemini API or a local Ollama server, at any dimension the model offers.
    # Changing provider, endpoint, model or dimensions starts a new embedding space: build
    # and activate a new index generation, and create the vector index for a new dimension
    # (python -m modelryx.vector_indexes ensure --dimensions N).
    ai_embedding_provider: Literal["openai_compatible", "voyage", "gemini", "ollama"] = (
        "openai_compatible"
    )
    ai_embedding_base_url: str | None = None
    ai_embedding_api_key: str | None = None
    ai_embedding_model: str = ""
    ai_embedding_allowed_origins: list[str] | None = None
    ai_embedding_space_version: str = Field(default="1", min_length=1, max_length=100)
    ai_embedding_dimensions: int = Field(default=1536, ge=16, le=4000)
    # Some OpenAI-compatible servers (older local servers, fixed-size models) reject the
    # "dimensions" request field; the returned vectors must still have the configured size.
    ai_embedding_send_dimensions: bool = True
    ai_request_timeout_seconds: int = Field(default=60, ge=1)
    ai_provider_limits_enabled: bool = True
    ai_provider_max_calls_per_request: int = Field(default=12, ge=1, le=100)
    ai_provider_request_deadline_seconds: int = Field(default=120, ge=1, le=600)
    # Retries of a provider call answered with 429 or a 5xx (rate limit, overload). Waits
    # follow Retry-After when sent, else exponential backoff, and never pass the deadline.
    ai_provider_max_retries: int = Field(default=2, ge=0, le=10)
    ai_retrieval_limit: int = 8
    ai_search_store_raw_queries: bool = False
    ai_search_history_retention_days: int = 30
    ai_feedback_retention_days: int = Field(default=30, ge=1, le=3650)
    ai_assistant_retention_days: int = Field(default=30, ge=1, le=3650)
    # Earlier turns (validated requests and evidence, not answer text) a follow-up question
    # can build on, such as "now only the released ones". 0 turns follow-ups off.
    ai_assistant_follow_up_turns: int = Field(default=5, ge=0, le=10)
    # L4: with a chat provider, Ask Modelryx may prepare controlled actions (fix an item's
    # name, description or category; open a draft engineering change) for designers. Nothing
    # is applied until the user confirms the proposal. Set false to keep the assistant
    # strictly read-only.
    ai_assistant_actions_enabled: bool = True
    # C3: with a chat provider, classification suggestions for one item let the model pick
    # among the rule-based candidate classes and fill attribute values. The review queue
    # always uses the rules only. Set false to keep suggestions rule-based everywhere.
    ai_classification_suggestions_enabled: bool = True
    require_release_approval: bool = False
    approval_required_count: int = 1
    approval_assembly_required_count: int = 1
    approval_due_hours: int = 72
    approval_emergency_due_hours: int = 4
    duplicate_metadata_weight: float = 0.75
    duplicate_embedding_weight: float = 0.25
    duplicate_engineering_min: float = 0.985
    duplicate_likely_min: float = 0.90
    duplicate_similar_min: float = 0.72
    duplicate_ai_review_min: float = 0.88
    duplicate_ai_review_max: float = 0.985
    duplicate_max_ai_candidates: int = 5

    @field_validator("database_pool_size", "database_max_overflow", "api_processes", mode="before")
    @classmethod
    def blank_pool_setting_is_derived(cls, value):
        # Compose passes unset variables as empty strings; empty means "derive it".
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("s3_endpoint_url", "s3_region", "work_root", mode="before")
    @classmethod
    def blank_means_unset(cls, value):
        # Compose passes unset optional variables as empty strings.
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("web_url")
    @classmethod
    def validate_web_url(cls, value: str) -> str:
        url = value.strip().rstrip("/")
        if url and (_provider_origin(url) is None):
            raise ValueError("MODELRYX_WEB_URL must be an address such as https://cad.example.com")
        return url

    @property
    def email_configured(self) -> bool:
        return bool(self.smtp_host.strip())

    @model_validator(mode="after")
    def require_usable_email(self) -> "Settings":
        if not self.email_configured:
            return self
        if "@" not in parseaddr(self.smtp_from)[1]:
            raise ValueError(
                "MODELRYX_SMTP_FROM must be an email address when MODELRYX_SMTP_HOST is set"
            )
        if self.smtp_username and self.smtp_security == "none":
            raise ValueError("MODELRYX_SMTP_USERNAME needs MODELRYX_SMTP_SECURITY=starttls or tls")
        return self

    @model_validator(mode="after")
    def require_s3_bucket(self) -> "Settings":
        if self.storage_backend == "s3" and not self.s3_bucket.strip():
            raise ValueError("MODELRYX_S3_BUCKET is required when MODELRYX_STORAGE_BACKEND=s3")
        return self

    @field_validator("session_cookie_secure", mode="before")
    @classmethod
    def session_cookie_secure_auto(cls, value: object) -> object:
        # Compose passes an empty value when unset; "auto" reads better in .env files.
        if isinstance(value, str) and value.strip().lower() in {"", "auto"}:
            return None
        return value

    @field_validator("trusted_proxies")
    @classmethod
    def validate_trusted_proxies(cls, values: list[str]) -> list[str]:
        for value in values:
            try:
                ipaddress.ip_network(value.strip(), strict=False)
            except ValueError as error:
                raise ValueError(
                    "MODELRYX_TRUSTED_PROXIES must list IP addresses or CIDR ranges"
                ) from error
        return [value.strip() for value in values]

    @field_validator("cad_worker_keys")
    @classmethod
    def validate_cad_worker_keys(cls, values: dict[str, str]) -> dict[str, str]:
        for configured in values:
            origin = worker_origin(configured)
            if origin is None or urlsplit(configured).path.strip("/"):
                raise ValueError(
                    "MODELRYX_CAD_WORKER_KEYS must be keyed by worker origin, "
                    "such as http://inventor-host:5091"
                )
        return values

    @field_validator("ai_chat_allowed_origins", "ai_embedding_allowed_origins")
    @classmethod
    def validate_provider_origins(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        origins = []
        for value in values:
            origin = _provider_origin(value, origin_only=True)
            if origin is None:
                raise ValueError(
                    "Use exact HTTP(S) origins with no credentials, paths, or wildcards"
                )
            origins.append(origin)
        return origins

    def allows_ai_provider(self, kind: Literal["chat", "embedding"], url: str) -> bool:
        allowlists = {
            "chat": self.ai_chat_allowed_origins,
            "embedding": self.ai_embedding_allowed_origins,
        }
        if kind not in allowlists:
            return False
        allowed = allowlists[kind]
        origin = _provider_origin(url)
        return origin is not None and (allowed is None or origin in allowed)

    @model_validator(mode="after")
    def secure_production_authentication(self) -> "Settings":
        if not 1 <= self.ai_search_history_retention_days <= 3650:
            raise ValueError("AI search history retention must be between 1 and 3650 days")
        if not 1 <= self.approval_required_count <= 5:
            raise ValueError("approval required count must be between 1 and 5")
        if not 1 <= self.approval_assembly_required_count <= 5:
            raise ValueError("assembly approval required count must be between 1 and 5")
        if not 1 <= self.approval_due_hours <= 8760:
            raise ValueError("approval due hours must be between 1 and 8760")
        if not 1 <= self.approval_emergency_due_hours <= 24:
            raise ValueError("emergency approval due hours must be between 1 and 24")
        duplicate_values = (
            self.duplicate_metadata_weight,
            self.duplicate_embedding_weight,
            self.duplicate_engineering_min,
            self.duplicate_likely_min,
            self.duplicate_similar_min,
            self.duplicate_ai_review_min,
            self.duplicate_ai_review_max,
        )
        if any(not 0 <= value <= 1 for value in duplicate_values):
            raise ValueError("duplicate detection weights and thresholds must be between 0 and 1")
        if abs(self.duplicate_metadata_weight + self.duplicate_embedding_weight - 1) > 1e-9:
            raise ValueError("duplicate metadata and embedding weights must total 1")
        if not (
            self.duplicate_engineering_min
            >= self.duplicate_likely_min
            >= self.duplicate_similar_min
        ):
            raise ValueError(
                "duplicate thresholds must be ordered engineering >= likely >= similar"
            )
        if self.duplicate_ai_review_min > self.duplicate_ai_review_max:
            raise ValueError("duplicate AI review minimum must not exceed its maximum")
        if not 0 <= self.duplicate_max_ai_candidates <= 20:
            raise ValueError("duplicate max AI candidates must be between 0 and 20")
        if self.session_cookie_samesite == "none" and self.session_cookie_secure is False:
            raise ValueError("session cookie SameSite=None requires a Secure cookie")
        if self.environment != "production":
            return self

        def is_placeholder(value: str) -> bool:
            normalized = value.strip().lower()
            return (
                normalized in {"admin", "password", "changeme"}
                or normalized.startswith(
                    ("replace-", "change-this-", "ci-only-", "local-validation-")
                )
                or len(set(normalized)) < 8
            )

        if len(self.jwt_secret.strip()) < 32 or is_placeholder(self.jwt_secret):
            raise ValueError("production requires a unique JWT secret of at least 32 characters")
        if len(self.bootstrap_admin_password.strip()) < 16 or is_placeholder(
            self.bootstrap_admin_password
        ):
            raise ValueError(
                "production requires a unique administrator password of at least 16 characters"
            )
        worker_keys = self.configured_worker_keys()
        for label, value in worker_keys:
            if len(value.strip()) < 32 or is_placeholder(value):
                raise ValueError(
                    f"production requires {label} to be a unique key of at least 32 characters"
                )
        dedicated = [value for label, value in worker_keys if label != "the shared worker key"]
        if len(set(dedicated)) != len(dedicated):
            raise ValueError("production requires a different key for each worker credential")
        if not self.worker_key_for(self.step_worker_url):
            raise ValueError(
                "production requires a STEP worker key (MODELRYX_STEP_WORKER_KEY) "
                "or the shared worker key"
            )
        return self

    def worker_key_for(self, url: str | None) -> str | None:
        """The key the server presents to the worker at ``url``; see resolve_worker_key."""
        return resolve_worker_key(self, url)

    def heartbeat_keys_for(self, worker_type: str) -> list[str]:
        """Keys accepted on heartbeats for ``worker_type``; see resolve_heartbeat_keys."""
        return resolve_heartbeat_keys(self, worker_type)

    def configured_worker_keys(self) -> list[tuple[str, str]]:
        """Every configured worker key with a label that names it but not its value."""
        keys: list[tuple[str, str]] = []
        if _present(self.internal_worker_key):
            keys.append(("the shared worker key", self.internal_worker_key))
        if _present(self.step_worker_key):
            keys.append(("MODELRYX_STEP_WORKER_KEY", self.step_worker_key))
        if _present(self.step_heartbeat_key):
            keys.append(("MODELRYX_STEP_HEARTBEAT_KEY", self.step_heartbeat_key))
        for origin, key in self.cad_worker_keys.items():
            if _present(key):
                keys.append((f"the CAD worker key for {origin}", key))
        for worker_type, value in self.worker_heartbeat_keys.items():
            for key in [value] if isinstance(value, str) else value:
                if _present(key):
                    keys.append((f"the {worker_type} heartbeat key", key))
        return keys


@lru_cache
def get_settings() -> Settings:
    return Settings()
