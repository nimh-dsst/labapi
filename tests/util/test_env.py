"""Unit tests for the environment-variable helpers."""

from __future__ import annotations

import builtins
import warnings

import pytest

import labapi.util.env
from labapi.util.env import getenv


def test_getenv_latches_when_dotenv_import_fails(monkeypatch):
    """Getenv attempts the dotenv import at most once, even when it fails."""
    labapi.util.env._loaded = False

    attempts = 0
    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        nonlocal attempts
        if name == "dotenv":
            attempts += 1
            raise ImportError("No module named 'dotenv'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)

    getenv("SOME_MISSING_KEY")
    getenv("ANOTHER_MISSING_KEY")

    assert attempts == 1
    assert labapi.util.env._loaded is True


def test_getenv_returns_new_name_without_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Getenv returns the LABAPI_ value without warning when only it is set."""
    monkeypatch.setenv("LABAPI_ACCESS_KEYID", "new_akid")
    monkeypatch.delenv("ACCESS_KEYID", raising=False)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert getenv("LABAPI_ACCESS_KEYID") == "new_akid"


@pytest.mark.parametrize(
    ("new_name", "old_name"),
    [
        ("LABAPI_API_URL", "API_URL"),
        ("LABAPI_ACCESS_KEYID", "ACCESS_KEYID"),
        ("LABAPI_ACCESS_PWD", "ACCESS_PWD"),
        ("LABAPI_AUTH_BROWSER", "LA_AUTH_BROWSER"),
    ],
)
def test_getenv_falls_back_to_deprecated_name_with_warning(
    monkeypatch: pytest.MonkeyPatch, new_name: str, old_name: str
) -> None:
    """Getenv reads the deprecated name and warns when the new name is unset."""
    monkeypatch.delenv(new_name, raising=False)
    monkeypatch.setenv(old_name, "old_value")

    with pytest.warns(
        DeprecationWarning,
        match=f"The {old_name} environment variable is deprecated; "
        f"use {new_name} instead",
    ):
        assert getenv(new_name, "fallback") == "old_value"


def test_getenv_prefers_new_name_when_both_are_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Getenv returns the LABAPI_ value without warning when both names are set."""
    monkeypatch.setenv("LABAPI_ACCESS_KEYID", "new_akid")
    monkeypatch.setenv("ACCESS_KEYID", "old_akid")

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert getenv("LABAPI_ACCESS_KEYID") == "new_akid"


def test_getenv_returns_default_when_neither_name_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Getenv returns the default without warning when neither name is set."""
    monkeypatch.delenv("LABAPI_API_URL", raising=False)
    monkeypatch.delenv("API_URL", raising=False)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert getenv("LABAPI_API_URL", "fallback") == "fallback"
        assert getenv("LABAPI_API_URL") is None


def test_getenv_reads_unmapped_key_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Getenv reads a key with no deprecated name exactly as before."""
    monkeypatch.setenv("SOME_OTHER_KEY", "value")
    monkeypatch.delenv("SOME_MISSING_KEY", raising=False)

    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert getenv("SOME_OTHER_KEY") == "value"
        assert getenv("SOME_OTHER_KEY", "fallback") == "value"
        assert getenv("SOME_MISSING_KEY") is None
        assert getenv("SOME_MISSING_KEY", "fallback") == "fallback"
