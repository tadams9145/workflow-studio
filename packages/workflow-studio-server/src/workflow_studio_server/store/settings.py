"""Open the store the settings name (06-SPECS section 1).

``STUDIO_DATABASE_URL`` is ``sqlite:///<path>`` or ``postgresql://<user>@<host>/<database>``
and never carries a password. ``STUDIO_DATABASE_AUTH`` is ``none`` (SQLite) or ``entra``:
the service's managed identity token is the password, fetched fresh for every connection.
The start-up wiring that replaces ``STUDIO_DATABASE`` goes through the lead.
"""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .interface import Signer


class StoreSettingError(ValueError):
    def __init__(self, setting: str, message: str):
        super().__init__(f"{setting}: {message}")
        self.setting = setting


def open_store(
    environ: Mapping[str, str],
    *,
    key: "bytes | Signer",
    token: Callable[[], str] | None = None,
) -> Any:
    url = environ.get("STUDIO_DATABASE_URL", "")
    auth = environ.get("STUDIO_DATABASE_AUTH", "none")
    if auth not in ("none", "entra"):
        raise StoreSettingError("STUDIO_DATABASE_AUTH", "Use none or entra.")
    if url.startswith("sqlite:///"):
        if auth != "none":
            raise StoreSettingError("STUDIO_DATABASE_AUTH", "SQLite takes none.")
        from .sqlite import SQLiteStore

        return SQLiteStore(Path(url.removeprefix("sqlite:///")), key=key)
    if url.startswith(("postgresql://", "postgres://")):
        from .postgres import PostgresStore, parse_url

        try:
            parse_url(url)
        except ValueError as error:
            raise StoreSettingError("STUDIO_DATABASE_URL", str(error)) from None
        if auth == "entra" and token is None:
            raise StoreSettingError("STUDIO_DATABASE_AUTH", "entra needs a token source.")
        return PostgresStore(url, key=key, password=token if auth == "entra" else None)
    raise StoreSettingError(
        "STUDIO_DATABASE_URL", "Use sqlite:///<path> or postgresql://<user>@<host>/<database>."
    )
