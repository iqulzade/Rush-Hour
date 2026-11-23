"""Settings from environment variables.

Secrets (the NATS app password, the admin token, the cookie key) are never printed:
they are left out of repr(), and an error names the variable, never its value.
"""

import os
from dataclasses import dataclass, field
from pathlib import Path

WEB = Path(__file__).resolve().parents[1]          # web-server/


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    nats_password: str = field(repr=False)
    admin_token: str = field(repr=False)
    cookie_key: bytes = field(repr=False)
    nats_url: str = "nats://10.13.2.3:4222"
    nats_user: str = "app"
    db_path: Path = WEB / "data" / "rush.db"
    cookie_secure: bool = False          # True behind Cloudflare (HTTPS), step 4b
    offset_limit_ms: float = 1.0         # Start needs |clock offset| below this
    ntp_host: str = "10.13.2.4"


def _required(name, min_length):
    value = os.environ.get(name, "")
    if len(value) < min_length:
        raise ConfigError(f"{name} is missing or shorter than {min_length} characters")
    return value


def from_env():
    key = _required("RUSH_COOKIE_KEY", 64)
    try:
        cookie_key = bytes.fromhex(key)
    except ValueError:
        raise ConfigError("RUSH_COOKIE_KEY must be hexadecimal") from None
    return Settings(
        nats_password=_required("NATS_APP_PASSWORD", 20),
        admin_token=_required("RUSH_ADMIN_TOKEN", 32),
        cookie_key=cookie_key,
        nats_url=os.environ.get("NATS_URL", Settings.nats_url),
        nats_user=os.environ.get("NATS_USER", Settings.nats_user),
        db_path=Path(os.environ.get("RUSH_DB", Settings.db_path)),
        cookie_secure=os.environ.get("RUSH_COOKIE_SECURE", "0") == "1",
        offset_limit_ms=float(os.environ.get("RUSH_OFFSET_LIMIT_MS", Settings.offset_limit_ms)),
        ntp_host=os.environ.get("RUSH_NTP_HOST", Settings.ntp_host),
    )
