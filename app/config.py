# app/config.py
"""Settings from environment variables, checked at start-up.

The app refuses to start with an unsafe production configuration (audit C5).
"""

import os


class ConfigError(RuntimeError):
    pass


def _bool(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


class Config:
    def __init__(self, overrides: dict | None = None):
        env = dict(os.environ)
        if overrides:
            env.update({k: v for k, v in overrides.items() if isinstance(v, str)})
        self.APP_ENV = env.get("APP_ENV", "development").lower()  # development | test | staging | production
        self.SECRET_KEY = env.get("SECRET_KEY", "")
        self.SQLALCHEMY_DATABASE_URI = env.get("DATABASE_URL", "")
        self.REDIS_URL = env.get("REDIS_URL", "")
        self.APP_ORIGIN = env.get("APP_ORIGIN", "http://localhost:5173")
        self.OTP_DEV_CODE = env.get("OTP_DEV_CODE") or None
        self.SMS_PROVIDER = env.get("SMS_PROVIDER", "console")
        # How sign-in codes travel. "whatsapp": the person sends the code FROM their phone to our
        # WhatsApp number (free to receive). "sms": we text the code to them (needs an SMS provider).
        self.SIGNIN_CHANNEL = env.get("SIGNIN_CHANNEL", "whatsapp").lower()
        dev_number = "+2340000000000" if self.APP_ENV in {"development", "test"} else ""
        self.WHATSAPP_NUMBER = env.get("WHATSAPP_NUMBER", dev_number)
        self.WHATSAPP_APP_SECRET = env.get("WHATSAPP_APP_SECRET", "")  # checks that webhooks really come from Meta
        self.WHATSAPP_VERIFY_TOKEN = env.get("WHATSAPP_VERIFY_TOKEN", "")  # any long random text, also typed into Meta
        self.WHATSAPP_TOKEN = env.get("WHATSAPP_TOKEN", "")  # optional: lets us reply "You're signed in"
        self.WHATSAPP_PHONE_NUMBER_ID = env.get("WHATSAPP_PHONE_NUMBER_ID", "")
        # Web Push (VAPID). Leave empty to switch push off; the bell still works.
        self.VAPID_PUBLIC_KEY = env.get("VAPID_PUBLIC_KEY", "")
        self.VAPID_PRIVATE_KEY = env.get("VAPID_PRIVATE_KEY", "")
        self.VAPID_SUBJECT = env.get("VAPID_SUBJECT", "")
        self.DISPLAY_TZ = env.get("DISPLAY_TZ", "Africa/Lagos")
        self.INVITE_DAYS = int(env.get("INVITE_DAYS", "7"))
        self.TRUSTED_PROXIES = int(env.get("TRUSTED_PROXIES", "0"))  # exact number of proxies in front (H7)
        self.RATELIMIT_ENABLED = not _bool(env.get("RATELIMIT_DISABLED"))
        self.VERSION = env.get("APP_VERSION", "dev")
        self.STORAGE_BACKEND = env.get("STORAGE_BACKEND", "memory")  # memory (dev/test) | s3
        self.STORAGE_ENDPOINT = env.get("STORAGE_ENDPOINT", "")
        self.STORAGE_BUCKET = env.get("STORAGE_BUCKET", "")
        self.STORAGE_KEY = env.get("STORAGE_KEY", "")
        self.STORAGE_SECRET = env.get("STORAGE_SECRET", "")

        self.SESSION_COOKIE_NAME = "kadabu_session"
        self.SESSION_COOKIE_SECURE = self.APP_ENV in {"staging", "production"}
        self.MAX_CONTENT_LENGTH = 256 * 1024  # JSON bodies only; photos go straight to storage
        self.SQLALCHEMY_ENGINE_OPTIONS = {
            "pool_pre_ping": True,
            # A stuck query or lock must not hold a worker forever (audit L11, H6).
            "connect_args": {"options": "-c statement_timeout=15000 -c lock_timeout=5000"},
        }
        self.RATELIMIT_STORAGE_URI = self.REDIS_URL or "memory://"
        self.RATELIMIT_STRATEGY = "fixed-window"
        self.RATELIMIT_HEADERS_ENABLED = True
        # If Redis is briefly down, let requests through rather than block all sign-in.
        # The per-code and per-day limits in the database still apply.
        self.RATELIMIT_SWALLOW_ERRORS = True

        if overrides:
            for k, v in overrides.items():
                setattr(self, k, v)

    @property
    def is_production(self) -> bool:
        return self.APP_ENV == "production"

    @property
    def dev_shortcuts_allowed(self) -> bool:
        """Dev sign-in code, console SMS and `flask seed` only work here."""
        return self.APP_ENV in {"development", "test"}

    def validate(self) -> None:
        problems = []
        if not self.SQLALCHEMY_DATABASE_URI:
            problems.append("DATABASE_URL is not set")
        if self.APP_ENV not in {"development", "test", "staging", "production"}:
            problems.append(f"APP_ENV={self.APP_ENV!r} is not one of development, test, staging, production")
        if self.APP_ENV in {"staging", "production"}:
            if len(self.SECRET_KEY) < 32:
                problems.append("SECRET_KEY must be at least 32 characters")
            if not self.REDIS_URL:
                problems.append("REDIS_URL is required so rate limits are shared by all workers")
            if not self.APP_ORIGIN.startswith("https://"):
                problems.append("APP_ORIGIN must be https")
            if self.SIGNIN_CHANNEL == "sms" and self.SMS_PROVIDER == "console":
                problems.append("SMS_PROVIDER=console only works in development and test")
            if self.SIGNIN_CHANNEL == "whatsapp":
                if not self.WHATSAPP_NUMBER.startswith("+"):
                    problems.append("WHATSAPP_NUMBER must be the business number in +234... form")
                if len(self.WHATSAPP_APP_SECRET) < 16 or len(self.WHATSAPP_VERIFY_TOKEN) < 16:
                    problems.append("WHATSAPP_APP_SECRET and WHATSAPP_VERIFY_TOKEN (16+ characters) are required")
                if bool(self.WHATSAPP_TOKEN) != bool(self.WHATSAPP_PHONE_NUMBER_ID):
                    problems.append("set both WHATSAPP_TOKEN and WHATSAPP_PHONE_NUMBER_ID, or neither")
            if self.STORAGE_BACKEND != "s3":
                problems.append("STORAGE_BACKEND must be s3 outside development and test")
            elif not (self.STORAGE_BUCKET and self.STORAGE_KEY and self.STORAGE_SECRET):
                problems.append("STORAGE_BUCKET, STORAGE_KEY and STORAGE_SECRET are required")
            if not self.RATELIMIT_ENABLED:
                problems.append("rate limits cannot be disabled outside development and test")
        vapid = [self.VAPID_PUBLIC_KEY, self.VAPID_PRIVATE_KEY, self.VAPID_SUBJECT]
        if any(vapid) and not all(vapid):
            problems.append("set all of VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY and VAPID_SUBJECT, or none")
        if self.VAPID_SUBJECT and not self.VAPID_SUBJECT.startswith(("mailto:", "https://")):
            problems.append("VAPID_SUBJECT must start with mailto: or https://")
        if self.SIGNIN_CHANNEL not in {"whatsapp", "sms"}:
            problems.append("SIGNIN_CHANNEL must be whatsapp or sms")
        if self.OTP_DEV_CODE and not self.dev_shortcuts_allowed:
            problems.append("OTP_DEV_CODE must be unset outside development and test")
        if problems:
            raise ConfigError("Unsafe or incomplete configuration: " + "; ".join(problems))

    def as_flask_dict(self) -> dict:
        return {k: getattr(self, k) for k in dir(self) if k.isupper()}
