"""Release 1 profile settings shared by service entry points."""

import re
from collections.abc import Mapping
from typing import Literal
from urllib.parse import SplitResult, urlsplit

Profile = Literal["development", "production"]
_SOURCE_ADAPTER = re.compile(r"BROKER_SOURCE_[A-Z0-9_]+_ADAPTER")


class ProfileError(ValueError):
    def __init__(self, setting: str, requirement: str) -> None:
        super().__init__(f"Set {setting} to {requirement}.")


def read_profile(environ: Mapping[str, str], setting: str) -> Profile:
    value = environ.get(setting, "development")
    if value == "development":
        return "development"
    if value == "production":
        return "production"
    raise ProfileError(setting, "development or production")


def _address(value: str, schemes: tuple[str, ...]) -> SplitResult | None:
    if any(c.isspace() or ord(c) < 32 or c in "\\?#" for c in value):
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    if (
        parts.scheme not in schemes
        or not parts.hostname
        or (
            parts.username is not None
            and (
                parts.scheme != "postgresql"
                or not re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", parts.username)
            )
        )
        or parts.password is not None
        or parts.netloc.endswith(":")
        or port == 0
    ):
        return None
    return parts


def load_studio_profile(environ: Mapping[str, str]) -> Profile:
    profile = read_profile(environ, "STUDIO_PROFILE")
    if profile == "development":
        return profile

    if environ.get("STUDIO_SIGN_IN_MODE") != "entra-token":
        raise ProfileError("STUDIO_SIGN_IN_MODE", "entra-token in production")
    database = _address(environ.get("STUDIO_DATABASE_URL", ""), ("postgresql",))
    if database is None or len(database.path) <= 1 or database.path.count("/") != 1:
        raise ProfileError("STUDIO_DATABASE_URL", "a PostgreSQL database without a password")
    if environ.get("STUDIO_DATABASE_AUTH") != "entra":
        raise ProfileError("STUDIO_DATABASE_AUTH", "entra in production")
    if _address(environ.get("STUDIO_BROKER", ""), ("http", "https")) is None:
        raise ProfileError("STUDIO_BROKER", "a broker service address in production")
    if environ.get("STUDIO_TELEMETRY") != "azure-monitor":
        raise ProfileError("STUDIO_TELEMETRY", "azure-monitor in production")
    for setting in ("STUDIO_ALLOW_UNCERTIFIED", "STUDIO_ALLOW_ROLE_APPLICATIONS"):
        if environ.get(setting, "false") != "false":
            raise ProfileError(setting, "false in production")
    return profile


def load_broker_profile(environ: Mapping[str, str]) -> Profile:
    profile = read_profile(environ, "BROKER_PROFILE")
    model = environ.get("BROKER_MODEL_ADAPTER")
    if model not in ("none", "scripted", "gateway"):
        raise ProfileError("BROKER_MODEL_ADAPTER", "none, scripted or gateway; azure is reserved")
    if profile == "production" and model == "scripted":
        raise ProfileError("BROKER_MODEL_ADAPTER", "none or gateway in production")
    for setting in sorted(name for name in environ if _SOURCE_ADAPTER.fullmatch(name)):
        adapter = environ[setting]
        if adapter not in ("fixture", "http-contract"):
            raise ProfileError(setting, "fixture or http-contract")
        if profile == "production" and adapter == "fixture":
            raise ProfileError(setting, "http-contract in production")
    return profile
