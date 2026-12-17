"""Application settings. Every secret comes from the environment, never source."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import ClassVar

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    # --- Mode ---------------------------------------------------------------
    # Which of three worlds this process is running in. `DEBUG` already gated
    # the two startup refusals below, but a boolean cannot express "a shared
    # test deployment: demo auth is fine, wildcard CORS is not", and it says
    # nothing about *data* -- whether a stub order lookup may answer at all.
    #
    #   demo        a public showcase. Stub data and demo customer auth are
    #               allowed, and every response says so.
    #   test        CI and local runs. Same allowances, no labelling duty.
    #   production  real customers. Stub data and demo auth are refused, and
    #               a missing provider returns `integration_not_configured`
    #               rather than a plausible invention.
    #
    # `DEBUG` is kept and still works; it now means verbose errors, not
    # permission. The two are checked independently, so DEBUG=true cannot
    # unlock anything `APP_MODE=production` forbids.
    app_mode: str = "production"

    # How a customer proves who they are before protected order data is
    # released. `demo` accepts a declared email without proving it and must
    # never run in production -- `validate_runtime()` refuses the combination.
    customer_auth_mode: str = "otp"

    host: str = "0.0.0.0"
    port: int = 8000
    debug: bool = False

    # Comma-separated list of allowed browser origins. "*" is rejected at startup
    # when debug is off, because the API returns customer data.
    cors_origins: str = "http://localhost:3000,http://localhost:5173"

    # --- LLM (optional) -----------------------------------------------------
    # With no key set, the agent runs fully on its deterministic path: rules for
    # classification, templates for replies. Every endpoint still works.
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"

    # Two tiers, because the two jobs have different economics. Classification
    # runs over the whole export and needs to be cheap; a customer-facing reply
    # is written once, is read by a person, and needs to be good.
    #
    # `openrouter_model` is kept as the drafting model's alias so existing .env
    # files and tests that set it keep working.
    classifier_model: str = "anthropic/claude-haiku-5.5"
    # Haiku 5.5 writes a four-paragraph support reply perfectly well at
    # $0.10/$0.50 per Mtok. Sonnet 5.5 is 20x the price for prose a customer
    # cannot tell apart; set DRAFTING_MODEL in .env to raise it where the
    # account has the credit for it.
    drafting_model: str = "anthropic/claude-haiku-5.5"

    # Per-million-token prices, used for the cost ledger and the budget ceiling.
    # Kept in config rather than hardcoded: provider prices change, and a wrong
    # price here would silently under-report spend.
    model_prices_usd_per_mtok: str = (
        "anthropic/claude-haiku-5.5=0.10/0.50,"
        "anthropic/claude-sonnet-5.5=2.00/10.00,"
        "anthropic/claude-opus-4.5=5.00/25.00,"
        "openai/gpt-4.1-mini=0.40/1.60"
    )

    # Tried in order when the preferred model cannot be used -- today that
    # means the account is out of credit (HTTP 402), which no retry fixes.
    # A free model keeps the agent on its model path at zero cost instead of
    # dropping the whole export back to templates, and the preferred model is
    # used again as soon as the account has credit.
    #
    # Comma-separated. Empty disables failover.
    fallback_models: str = "nvidia/nemotron-3.5-lightning:free"

    # Extended thinking, off by default. Neither job here benefits from it:
    # classification is a six-way choice and drafting is prose. Left on, Haiku
    # 5.5 spent an entire 1,000-token budget on reasoning and returned an empty
    # message, which the guardrails then had to reject as truncated. Turn it on
    # only with a model and a token budget that can afford it.
    llm_reasoning_enabled: bool = False

    # --- LLM reliability ----------------------------------------------------
    llm_connect_timeout_seconds: float = 5.0
    llm_read_timeout_seconds: float = 45.0
    llm_timeout_seconds: float = 45.0        # kept for backwards compatibility
    llm_max_tokens: int = 1024
    llm_max_attempts: int = 3                # 1 try + 2 retries
    llm_backoff_base_seconds: float = 0.5
    llm_backoff_max_seconds: float = 8.0
    llm_max_concurrency: int = 8             # in flight at once, provider-friendly

    # Circuit breaker: after this many consecutive failures the client stops
    # calling the provider and fails fast, so one outage does not add 45s of
    # timeout to every request. It half-opens after the cooldown.
    llm_circuit_fail_threshold: int = 5
    llm_circuit_cooldown_seconds: float = 30.0

    # Identical prompts within this window reuse the first answer. Duplicate
    # complaints are common in this export, so this is a real saving.
    llm_cache_ttl_seconds: float = 900.0
    llm_cache_max_entries: int = 2048

    # Hard ceiling on spend for the life of the process. When it is reached the
    # client refuses further calls and the agent degrades to rules and templates
    # rather than running up a bill. 0 disables the ceiling.
    llm_budget_usd: float = 5.0

    # --- Agent behaviour ----------------------------------------------------
    # Let the model write customer-facing replies. The draft is still checked by
    # the guardrails in drafting.py and still gated by policy.py before it can be
    # sent; this only decides who writes the prose.
    llm_drafting_enabled: bool = True

    # Drafting every one of 2,000 tickets at startup would cost real money for
    # replies nobody has read. Batch uses templates; the LLM writes the reply
    # when a ticket is actually opened or triaged on demand.
    llm_draft_in_batch: bool = False

    # Whether the startup re-triage of the whole export may ask the model for
    # a second opinion on the tickets the rules could not place.
    #
    # Off, because it was spending the entire free allowance before anyone
    # typed a word. Every start sent the same ~60 rule-abstained tickets to
    # the model -- 60 to 64 calls per boot, measured across 23 local starts --
    # and an OpenRouter account without purchased credit gets 50 free
    # requests a day. On a host that sleeps when idle, every wake is a boot,
    # so the day's allowance was gone before the first customer arrived and
    # every chat reply fell back to a template.
    #
    # With it off, those tickets stay unclassified, which routes them to a
    # person -- the same thing that happens whenever the model is unavailable.
    # A model pass over the backlog is still one request away: POST
    # /api/triage/batch, which an operator runs on purpose.
    llm_classify_on_startup: bool = False

    # --- Inbound webhooks ---------------------------------------------------
    # Real-time complaints from the channels the client already uses. Each
    # provider is off until its secret is set: an unconfigured provider answers
    # 503 rather than accepting unverified traffic.
    twilio_auth_token: str = ""          # WhatsApp and SMS; signs the body
    mailgun_signing_key: str = ""        # email; signs timestamp+token
    sendgrid_inbound_token: str = ""     # email; bearer only -- see app/inbound.py

    # How stale a signed request may be. Mailgun's signature does not cover the
    # body, so this window plus the single-use token is what stops a replay.
    inbound_timestamp_tolerance_seconds: int = 300

    # Largest webhook body accepted. An inbound email carries quoted history
    # and sometimes an entire thread; past this it is refused rather than
    # read into memory.
    inbound_max_body_bytes: int = 1024 * 1024

    # The public URL these webhooks are reached on. Twilio signs the URL it
    # posted to, so behind a proxy that terminates TLS the scheme and host the
    # app sees are not the ones Twilio signed, and verification fails until
    # this is set to the real one.
    inbound_public_base_url: str = ""

    # --- Logging ------------------------------------------------------------
    # "text" for a terminal, "json" for anything shipping logs to a collector.
    log_level: str = "INFO"
    log_format: str = "text"

    # --- Database -----------------------------------------------------------
    # PostgreSQL is the deployment target:
    #   postgresql+asyncpg://user:password@host:5432/triage
    # SQLite is the default so a clone runs with nothing else installed, and so
    # the tests are fast. Both run the same schema; see app/db.py.
    database_url: str = f"sqlite+aiosqlite:///{BASE_DIR / 'data' / 'triage.db'}"
    db_echo: bool = False
    db_pool_size: int = 10
    db_max_overflow: int = 20
    db_pool_timeout_seconds: int = 30
    # Recycle below any proxy or database idle timeout, or a pooled connection
    # comes back dead and the request that drew it fails.
    db_pool_recycle_seconds: int = 1800

    # --- Authentication -----------------------------------------------------
    # Comma-separated <sha256>:<operator name>:<role>, roles viewer|approver|admin.
    # Only digests live here: a leaked .env exposes no usable credential. Mint a
    # key with `python -m scripts.mint_api_key`.
    #
    # Empty is allowed only with DEBUG=true. The app refuses to start otherwise,
    # the same way it refuses a wildcard CORS origin, because these endpoints
    # return customer data and can approve a refund.
    api_keys: str = ""

    # One operator key given as the secret itself rather than its digest, for
    # hosting platforms that generate secrets: render.yaml declares it with
    # `generateValue: true`, so Render creates a strong random value and the
    # service starts with authentication on without anyone typing anything.
    # It is hashed at startup and from then on behaves exactly like an
    # API_KEYS entry, as an admin called "platform.operator". Read it from the
    # platform's dashboard to sign in to the console. Never logged.
    #
    # Why it exists: on the first Render deploy, API_KEYS was left empty and
    # the service refused to start -- correctly -- and the dashboard field
    # proved hard to set. A generated key removes the manual step without
    # removing the requirement.
    operator_key: str = ""

    # --- LOG-001 thresholds -------------------------------------------------
    # The ticket's defaults, as configuration rather than constants. Currency
    # is named explicitly: the generated export is in USD and stays that way,
    # so a limit and a value can only be compared once both are in the same
    # unit. `money.py` does that conversion and refuses to guess a rate.
    operating_currency: str = "INR"

    # A refund above this needs a human, whatever else is true.
    refund_approval_limit: float = 5000.0
    # An order at or above this is flagged for review on any dispute or claim.
    high_value_order: float = 20000.0

    # Per customer query, across the whole pipeline. Not the retry budget of a
    # single call, which is llm_max_attempts.
    max_llm_calls_per_query: int = 3

    # One timeout for outbound providers and the model, per the ticket.
    request_timeout_seconds: float = 15.0

    # --- LOG-002 ------------------------------------------------------------
    # How many tickets a batch job works on at once. The job is the unit that
    # has a budget, not the process: `llm_budget_usd` is a ceiling on a whole
    # run and cannot stop one runaway job without stopping everything after it.
    batch_concurrency: int = 5
    # Dollars one batch job may spend before it stops cleanly, finishing what
    # is in flight and reporting how far it got. 0 means no job ceiling.
    batch_token_budget_usd: float = 0.0

    # How long a verified customer session stays valid.
    session_ttl_minutes: int = 30
    # Wrong codes before the challenge is locked and the address rate-limited.
    otp_max_attempts: int = 5

    # --- Chat ---------------------------------------------------------------
    # How many earlier turns are replayed to the model. Bounded because a
    # conversation has no natural end and the context window does.
    chat_history_turns: int = 8
    chat_max_message_chars: int = 4000

    # Rate limits on the public chat. See app/ratelimit.py for why there are
    # two layers. The global ones are counted from stored messages, so they
    # hold across restarts; 0 switches a limit off.
    chat_rate_global_per_minute: int = 60
    chat_rate_global_per_day: int = 2000
    chat_rate_per_client_per_minute: int = 8
    # How many proxies sit in front of this service and append to
    # X-Forwarded-For. 2 for the public site (Netlify, then Render's router);
    # 1 behind a single proxy such as the compose stack's nginx.
    trusted_proxy_hops: int = 1

    # --- Agent policy -------------------------------------------------------
    # Any remedy above this value, in the customer's own currency, goes to a human.
    max_auto_approval_value: float = 50.0
    # Severity at or above this goes to a human regardless of value.
    severity_escalation_threshold: float = 0.80
    # Confidence below this means the agent declines to classify and routes to a human.
    min_classification_confidence: float = 0.35

    # --- Data ---------------------------------------------------------------
    complaints_csv: Path = BASE_DIR / "data" / "complaints_raw.csv"
    knowledge_db_dir: Path = BASE_DIR / "rag_db"
    upload_dir: Path = BASE_DIR / "uploads"
    max_upload_bytes: int = 25 * 1024 * 1024

    @field_validator("database_url", mode="after")
    @classmethod
    def _async_driver(cls, url: str) -> str:
        """
        Accept a PostgreSQL URL the way hosting providers hand it out.

        Render, Heroku, Railway and Fly all supply `postgresql://` or the older
        `postgres://`. SQLAlchemy reads either as "use the synchronous psycopg
        driver", which this app does not install, so the service crashed at
        boot with `ModuleNotFoundError: No module named 'psycopg'` -- verified
        by starting it with exactly the URL Render provides. DEPLOYMENT.md
        used to work around that with a manual edit on the dashboard, and a
        missed manual step on a first deploy is a crash loop.

        Only the bare forms are rewritten. A URL that already names a driver,
        `postgresql+asyncpg://` or anything else, is the operator's explicit
        choice and is left exactly as given.

        `sslmode` is libpq's spelling and asyncpg rejects it; asyncpg's is
        `ssl`, with the same values. Translated rather than dropped, because
        dropping it would silently turn a required TLS connection into an
        optional one.
        """
        for bare in ("postgres://", "postgresql://"):
            if url.startswith(bare):
                url = "postgresql+asyncpg://" + url[len(bare):]
                break
        else:
            return url

        if "?" in url:
            base, _, query = url.partition("?")
            parts = [
                "ssl=" + part.split("=", 1)[1] if part.startswith("sslmode=") else part
                for part in query.split("&")
            ]
            url = base + "?" + "&".join(parts)
        return url

    APP_MODES: ClassVar[tuple[str, ...]] = ("demo", "test", "production")
    CUSTOMER_AUTH_MODES: ClassVar[tuple[str, ...]] = ("otp", "demo")

    @property
    def mode(self) -> str:
        """`app_mode`, lowercased and whitespace-stripped."""
        return self.app_mode.strip().lower()

    @property
    def is_production(self) -> bool:
        """
        Whether real customers are on the other end.

        Deliberately not `not debug`: a verbose-error flag and a this-is-live
        flag are different questions, and conflating them is how a demo
        allowance reaches production.
        """
        return self.mode == "production"

    @property
    def demo_data_allowed(self) -> bool:
        """Whether a stub order lookup may answer a question at all."""
        return not self.is_production

    @property
    def customer_auth(self) -> str:
        return self.customer_auth_mode.strip().lower()

    def validate_runtime(self) -> list[str]:
        """
        Every reason this configuration must not start, in one list.

        Returned rather than raised, and collected rather than short-circuited,
        so a misconfigured deployment learns all of its problems at once
        instead of one per restart. `main.py` raises on a non-empty result.

        No message may contain a secret: each names the variable and what to
        set it to, never the value it currently holds.
        """
        problems: list[str] = []

        if self.mode not in self.APP_MODES:
            problems.append(
                f"APP_MODE must be one of {', '.join(self.APP_MODES)}; "
                f"got {self.mode!r}."
            )
        if self.customer_auth not in self.CUSTOMER_AUTH_MODES:
            problems.append(
                "CUSTOMER_AUTH_MODE must be one of "
                f"{', '.join(self.CUSTOMER_AUTH_MODES)}; got {self.customer_auth!r}."
            )

        # A generated key is ~44 characters of random base64. Anything short is
        # someone typing a password into the field, which this is not.
        if self.operator_key.strip() and len(self.operator_key.strip()) < 32:
            problems.append(
                "OPERATOR_KEY is shorter than 32 characters. Let the platform "
                "generate it (render.yaml: generateValue: true), or use "
                "`python -m scripts.mint_api_key` and API_KEYS instead."
            )

        # Parsed here, not only at first use, so a malformed entry is one of
        # the collected problems rather than a bare traceback. The entry is
        # not quoted: a secret pasted where the digest belongs would be in it.
        try:
            self.api_key_principals
        except ValueError:
            problems.append(
                "API_KEYS has a malformed entry. Each entry must be "
                "<64-character sha256 digest>:<name>:<role>, comma-separated; "
                "mint one with `python -m scripts.mint_api_key <name> <role>`."
            )

        if self.is_production:
            # Demo customer auth accepts a declared email as proof of identity.
            # In production that is an open door to every order in the system.
            if self.customer_auth == "demo":
                problems.append(
                    "CUSTOMER_AUTH_MODE=demo with APP_MODE=production. Demo auth "
                    "accepts an unproven email as identity, which would release "
                    "one customer's order data to anyone who names it. Set "
                    "CUSTOMER_AUTH_MODE=otp, or APP_MODE=demo."
                )
            if "*" in self.cors_origin_list:
                problems.append(
                    "CORS_ORIGINS is '*' with APP_MODE=production. Set it to the "
                    "frontend's real origin."
                )
            if not self.auth_configured:
                problems.append(
                    "API_KEYS and OPERATOR_KEY are both empty with "
                    "APP_MODE=production. On Render, render.yaml generates "
                    "OPERATOR_KEY; elsewhere, mint a key with "
                    "`python -m scripts.mint_api_key <name> <role>` and set API_KEYS."
                )

        return problems

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def llm_enabled(self) -> bool:
        return bool(self.openrouter_api_key.strip())

    @property
    def openrouter_model(self) -> str:
        """Backwards-compatible alias for the drafting model."""
        return self.drafting_model

    @property
    def api_key_principals(self) -> dict:
        """{sha256 digest: Principal}. Parsed on each access, then cached by
        lru_cache on get_settings, so a malformed entry fails loudly at startup."""
        from .auth import Principal, Role, hash_key, parse_api_keys

        principals = parse_api_keys(self.api_keys)
        if self.operator_key.strip():
            principals[hash_key(self.operator_key)] = Principal(
                name="platform.operator", role=Role.ADMIN
            )
        return principals

    @property
    def auth_configured(self) -> bool:
        """
        Whether at least one operator key actually parses.

        Not whether the setting is non-empty. `API_KEYS=""`, `","` or a bare
        `API_KEYS=` (after the paste-prefix strip in auth.py) are all
        non-empty strings that parse to *no keys*, and the old check let
        production start with them -- after which every request ran as the
        anonymous admin. Found in code review, verified by constructing each.

        A malformed entry counts as configured here: it is not "no auth", it
        is broken auth, and `validate_runtime()` refuses it separately with a
        message that does not quote the entry.
        """
        try:
            return bool(self.api_key_principals)
        except ValueError:
            return True

    @property
    def fallback_model_list(self) -> list[str]:
        return [m.strip() for m in self.fallback_models.split(",") if m.strip()]

    @property
    def model_prices(self) -> dict[str, tuple[float, float]]:
        """
        {model: (usd_per_mtok_in, usd_per_mtok_out)}.

        A model missing from this table is priced at 0 and reported as unpriced
        rather than guessed, so the ledger never invents a number.
        """
        prices: dict[str, tuple[float, float]] = {}
        for entry in self.model_prices_usd_per_mtok.split(","):
            entry = entry.strip()
            if not entry or "=" not in entry:
                continue
            name, _, rates = entry.partition("=")
            inp, _, out = rates.partition("/")
            try:
                prices[name.strip()] = (float(inp), float(out))
            except ValueError:
                continue
        return prices


@lru_cache
def get_settings() -> Settings:
    return Settings()
