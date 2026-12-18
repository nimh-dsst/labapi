"""Helpers for reading environment variables with optional `.env` loading."""

import contextlib
import warnings
from os import getenv as _getenv
from typing import TypeVar, overload

_loaded = False
T = TypeVar("T")

# Current variable name -> the deprecated name it replaced.
_DEPRECATED_NAMES = {
    "LABAPI_API_URL": "API_URL",
    "LABAPI_ACCESS_KEYID": "ACCESS_KEYID",
    "LABAPI_ACCESS_PWD": "ACCESS_PWD",
    "LABAPI_AUTH_BROWSER": "LA_AUTH_BROWSER",
}


@overload
def getenv(key: str) -> str | None: ...


@overload
def getenv(key: str, default: None) -> str | None: ...


@overload
def getenv(key: str, default: T) -> str | T: ...


def getenv(key: str, default: T | None = None) -> str | T | None:
    """Return an environment variable, loading ``.env`` on first use.

    If ``python-dotenv`` is installed, this wrapper calls ``load_dotenv()``
    the first time it is used so values from a local ``.env`` file are
    available through :func:`os.getenv`.

    If ``key`` is unset and replaced a deprecated name, the deprecated name
    is read instead and a :class:`DeprecationWarning` is emitted.

    :param key: The environment variable name to look up.
    :param default: The value to return when ``key`` is not set.
    :returns: The environment variable value, or ``default`` if unset.
    """
    global _loaded

    if not _loaded:
        _loaded = True
        with contextlib.suppress(ImportError):
            from dotenv import load_dotenv  # pyright: ignore[reportMissingImports]

            load_dotenv()

    value = _getenv(key)
    old_key = _DEPRECATED_NAMES.get(key)
    if value is None and old_key is not None:
        value = _getenv(old_key)
        if value is not None:
            warnings.warn(
                f"The {old_key} environment variable is deprecated; use {key} instead.",
                DeprecationWarning,
                stacklevel=3,
            )

    return default if value is None else value
