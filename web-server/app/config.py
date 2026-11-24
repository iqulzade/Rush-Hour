"""Settings from environment variables.

Secrets (the NATS app password, the admin token, the cookie key) are never printed:
they are left out of repr(), and an error names the variable, never its value.
"""

import os
import re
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
    durable: str = "rush-app"            # the JetStream consumer; the service has its own, so a
                                         # local run next to it cannot take its events
    db_path: Path = WEB / "data" / "rush.db"
    # Service mode (behind Cloudflare, HTTPS): all three are set, or none (a local run).
    cookie_secure: bool = False
    public_host: str = ""                # students and the Live tab
    admin_host: str = ""                 # the only name on which admin routes exist
    offset_limit_ms: float = 1.0         # Start needs |clock offset| below this
    ntp_host: str = "10.13.2.4"


def _required(name, min_length):
    value = os.environ.get(name, "")
    if len(value) < min_length:
        raise ConfigError(f"{name} is missing or shorter than {min_length} characters")
    return value


def _service_mode():
    """(cookie_secure, public_host, admin_host). Half a configuration is refused: secure
    cookies without names would answer every name, names without them would send the
    cookie over HTTP."""
    secure = os.environ.get("RUSH_COOKIE_SECURE", "0") == "1"
    names = [os.environ.get(key, "").strip().lower() for key in ("RUSH_PUBLIC_HOST", "RUSH_ADMIN_HOST")]
    if not secure and not any(names):
        return False, "", ""
    if not secure or names[0] == names[1] or not all(re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", n) for n in names):
        raise ConfigError("RUSH_COOKIE_SECURE=1, RUSH_PUBLIC_HOST and RUSH_ADMIN_HOST belong together: "
                          "two different host names, without https:// or a port")
    return True, names[0], names[1]


def from_env():
    key = _required("RUSH_COOKIE_KEY", 64)
    try:
        cookie_key = bytes.fromhex(key)
    except ValueError:
        raise ConfigError("RUSH_COOKIE_KEY must be hexadecimal") from None
    secure, public_host, admin_host = _service_mode()
    return Settings(
        nats_password=_required("NATS_APP_PASSWORD", 20),
        admin_token=_required("RUSH_ADMIN_TOKEN", 32),
        cookie_key=cookie_key,
        nats_url=os.environ.get("NATS_URL", Settings.nats_url),
        nats_user=os.environ.get("NATS_USER", Settings.nats_user),
        durable=os.environ.get("RUSH_DURABLE", Settings.durable),
        db_path=Path(os.environ.get("RUSH_DB", Settings.db_path)),
        cookie_secure=secure, public_host=public_host, admin_host=admin_host,
        offset_limit_ms=float(os.environ.get("RUSH_OFFSET_LIMIT_MS", Settings.offset_limit_ms)),
        ntp_host=os.environ.get("RUSH_NTP_HOST", Settings.ntp_host),
    )
