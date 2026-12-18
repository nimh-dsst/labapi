"""Unit tests for Client class."""

from __future__ import annotations

import contextlib
import copy
import socket
import ssl
import sys
import traceback
import warnings
from datetime import UTC, datetime, timedelta
from http.client import HTTPConnection
from os import getenv
from threading import Thread
from time import monotonic, sleep
from typing import TypedDict
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qsl, urlsplit

import pytest
import truststore
from lxml.etree import XMLSyntaxError
from requests import Request, Response
from requests.adapters import HTTPAdapter
from requests.exceptions import ChunkedEncodingError, StreamConsumedError
from requests.exceptions import ConnectionError as RequestsConnectionError
from urllib3.exceptions import MaxRetryError, NewConnectionError, ProtocolError

from labapi import Client, TransportError, User
from labapi.client import StreamingResponse, _313HTTPAdapter
from labapi.exceptions import ApiError, AuthenticationError


class ConstructUrlKwargs(TypedDict, total=False):
    """Optional keyword arguments accepted by construct_url helper tests."""

    should_prefix_api: bool


class FakeLoopbackTCPServer:
    """Simple test double for a bound auth callback listener."""

    def __init__(self, server_address, _handler_cls):
        """Initialize the fake server with the bound address."""
        self.server_address = server_address
        self.timeout: float | None = None

    def __enter__(self):
        """Return the fake server as a context manager."""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Leave the fake server context without suppressing exceptions."""
        return False

    def server_close(self):
        """Record a no-op close for API compatibility."""


def make_response(
    status_code: int,
    body: str,
    url: str = "https://api.test.com/endpoint",
) -> Response:
    """Build a concrete requests.Response object for unit tests."""
    response = Response()
    response.status_code = status_code
    response.url = url
    response._content = body.encode("utf-8")
    response.encoding = "utf-8"
    return response


SIGNED_URL_SECRETS = (
    "SECRET-AKID",
    "SECRET-SIG",
    "SECRET-AUTH-CODE",
    "user%40example.com",
)
SIGNED_URL = (
    "https://api.test.com/api/users/user_access_info"
    "?login_or_email=user%40example.com&password=SECRET-AUTH-CODE"
    "&akid=SECRET-AKID&expires=1700000000000&sig=SECRET-SIG"
)


def raise_requests_connection_error(url: str, **_kwargs: object) -> Response:
    """Fail like ``HTTPAdapter.send`` does when the host is unreachable.

    The urllib3 error names the path and query string, and requests wraps it
    while still handling it (so it is ``__context__``) and attaches the
    prepared request carrying the full signed URL.
    """
    parts = urlsplit(url)
    try:
        raise MaxRetryError(
            Mock(),
            f"{parts.path}?{parts.query}",
            reason=NewConnectionError(Mock(), "Failed to establish a new connection"),
        )
    except MaxRetryError as e:
        raise RequestsConnectionError(e, request=Request("GET", url).prepare())  # noqa: B904


def reserve_local_port() -> int:
    """Reserve an ephemeral localhost port for loopback auth tests."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_for_local_listener(port: int, *, timeout: float = 2.0) -> None:
    """Wait until a local TCP listener is accepting connections."""
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        sleep(0.01)

    raise AssertionError("Timed out waiting for the auth callback listener to bind")


def local_get(port: int, path: str) -> tuple[int, str]:
    """Issue a simple loopback GET request for auth callback tests."""
    connection = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", path)
        response = connection.getresponse()
        return response.status, response.read().decode("utf-8")
    finally:
        connection.close()


def https_adapter(client: Client) -> HTTPAdapter:
    """Return the requests adapter the client's session uses for HTTPS."""
    adapter = client.session.get_adapter("https://api.test.com")
    assert isinstance(adapter, HTTPAdapter)
    return adapter


class TestClientUnit:
    """Pure unit tests with all dependencies mocked."""

    def test_client_signature_deterministic(self):
        """Test Client._signature generates deterministic signature."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        sig1 = client._signature("test_method", 1234567890000)
        sig2 = client._signature("test_method", 1234567890000)

        assert isinstance(sig1, str)
        assert len(sig1) > 0
        assert sig1 == sig2

    def test_client_signature_different_inputs(self):
        """Test Client._signature produces different signatures for different inputs."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        sig1 = client._signature("method1", 1234567890000)
        sig2 = client._signature("method2", 1234567890000)
        sig3 = client._signature("method1", 9999999999999)

        assert sig1 != sig2
        assert sig1 != sig3

    def test_client_sign_url_adds_parameters(self):
        """Test Client._sign_url adds required query parameters."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        url = "https://api.test.com/api/test_endpoint?param=value"
        signed_url = client._sign_url(url, "test_endpoint", timedelta(seconds=30))

        assert "akid=test_akid" in signed_url
        assert "expires=" in signed_url
        assert "sig=" in signed_url
        assert "param=value" in signed_url

    def test_client_construct_url_simple(self):
        """Test Client.construct_url with simple string API method."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        url = client.construct_url("users/get_info", {"uid": "123"}, expires_in=None)

        assert "api.test.com/api/users/get_info" in url
        assert "uid=123" in url
        assert "akid=test_akid" in url

    def test_client_construct_url_with_sequence(self):
        """Test Client.construct_url with sequence of path segments."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        url = client.construct_url(
            ["users", "get_info"], {"uid": "123"}, expires_in=None
        )

        assert "api.test.com/api/users/get_info" in url

    def test_client_construct_url_no_prefix(self):
        """Test Client.construct_url with should_prefix_api=False."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        url = client.construct_url(
            "user_login",
            {"redirect": "http://localhost"},
            expires_in=None,
            should_prefix_api=False,
        )

        assert "/api/" not in url
        assert "/user_login" in url

    def test_client_construct_url_custom_signature(self):
        """Test Client.construct_url with custom signature_method."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        url = client.construct_url(
            "api_user_login",
            {"redirect": "http://localhost"},
            expires_in=None,
            should_prefix_api=False,
            signature_method="http://localhost",
        )

        assert "/api_user_login" in url
        assert "akid=test_akid" in url

    def test_client_construct_url_retains_blank_query_param(self):
        """Test construct_url keeps explicitly-blank query parameter values."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        url = client.construct_url("entries/update", {"caption": ""}, expires_in=None)

        query = dict(parse_qsl(urlsplit(url).query, keep_blank_values=True))
        assert "caption" in query
        assert query["caption"] == ""
        assert "caption=" in url

    @pytest.mark.parametrize(
        ("api_method_uri", "kwargs"),
        [
            ("", {}),
            ("/", {}),
            (["", "   "], {}),
            ("api", {"should_prefix_api": False}),
        ],
    )
    def test_client_construct_url_rejects_empty_normalized_paths(
        self,
        api_method_uri: str | list[str],
        kwargs: ConstructUrlKwargs,
    ):
        """Test construct_url rejects paths that normalize to no segments."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        with pytest.raises(
            ValueError,
            match="api_method_uri must contain at least one non-empty path segment",
        ):
            client.construct_url(api_method_uri, {"uid": "123"}, **kwargs)

    def test_client_generate_auth_url(self):
        """Test Client.generate_auth_url generates correct authentication URL."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        redirect_url = "http://localhost:8089/"
        auth_url = client.generate_auth_url(redirect_url)

        assert "api.test.com" in auth_url
        assert "api_user_login" in auth_url
        # redirect_uri is URL-encoded in the query string
        assert "redirect_uri=http%3A%2F%2Flocalhost%3A8089%2F" in auth_url
        assert "akid=test_akid" in auth_url

    def test_client_generate_auth_url_uses_longer_expiry(self):
        """Test auth URLs use a longer auth-specific expiration window."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        fixed_now = datetime(2026, 4, 1, 12, 0, 0, tzinfo=UTC)

        with patch("labapi.client.datetime") as mock_datetime:
            mock_datetime.now.return_value = fixed_now
            auth_url = client.generate_auth_url("http://localhost:8089/")

        expires = dict(parse_qsl(urlsplit(auth_url).query))["expires"]
        assert int(expires) == round(
            (fixed_now + timedelta(minutes=5)).timestamp() * 1000
        )

    def test_client_construct_url_defaults_to_sixty_second_expiry(self):
        """Test ordinary signed URLs still use the default 60 second TTL."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        fixed_now = datetime(2026, 4, 1, 12, 0, 0, tzinfo=UTC)

        with patch("labapi.client.datetime") as mock_datetime:
            mock_datetime.now.return_value = fixed_now
            signed_url = client.construct_url("users/get_info", {"uid": "123"})

        expires = dict(parse_qsl(urlsplit(signed_url).query))["expires"]
        assert int(expires) == round(
            (fixed_now + timedelta(seconds=60)).timestamp() * 1000
        )

    def test_client_construct_url_accepts_absolute_datetime_expiry(self):
        """Test construct_url preserves explicit absolute expiration datetimes."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        fixed_now = datetime(2026, 4, 1, 12, 0, 0, tzinfo=UTC)
        absolute_expiry = fixed_now + timedelta(minutes=5)

        with patch("labapi.client.datetime") as mock_datetime:
            mock_datetime.now.return_value = fixed_now
            signed_url = client.construct_url(
                "users/get_info",
                {"uid": "123"},
                expires_in=absolute_expiry,
            )

        expires = dict(parse_qsl(urlsplit(signed_url).query))["expires"]
        assert int(expires) == round(absolute_expiry.timestamp() * 1000)

    @pytest.mark.parametrize("expires_in", [timedelta(0), timedelta(seconds=-1)])
    def test_client_construct_url_rejects_non_positive_duration_expiry(
        self, expires_in: timedelta
    ):
        """Test explicit non-positive duration expiries are rejected."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        with pytest.raises(ValueError, match="positive duration"):
            client.construct_url(
                "users/get_info",
                {"uid": "123"},
                expires_in=expires_in,
            )

    def test_client_construct_url_rejects_expired_absolute_datetime(self):
        """Test explicit expired absolute datetime expiries are rejected."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        fixed_now = datetime(2026, 4, 1, 12, 0, 0, tzinfo=UTC)

        with patch("labapi.client.datetime") as mock_datetime:
            mock_datetime.now.return_value = fixed_now
            with pytest.raises(ValueError, match="future datetime"):
                client.construct_url(
                    "users/get_info",
                    {"uid": "123"},
                    expires_in=fixed_now,
                )

    def test_client_api_get_parses_raw_response_bytes(self):
        """Test Client.api_get parses response.content rather than re-encoded text."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = Response()
        response.status_code = 200
        response.encoding = "iso-8859-1"
        response._content = (
            b'<?xml version="1.0" encoding="ISO-8859-1"?>'
            b"<root><value>caf\xe9</value></root>"
        )
        client.raw_api_get = Mock(return_value=response)  # pyright: ignore[reportAttributeAccessIssue]

        result = client.api_get("test_endpoint")

        assert result.findtext("./value") == "café"

    def test_client_api_post_parses_raw_response_bytes(self):
        """Test Client.api_post parses response.content rather than re-encoded text."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = Response()
        response.status_code = 200
        response.encoding = "iso-8859-1"
        response._content = (
            b'<?xml version="1.0" encoding="ISO-8859-1"?>'
            b"<root><value>caf\xe9</value></root>"
        )
        client.raw_api_post = Mock(return_value=response)  # pyright: ignore[reportAttributeAccessIssue]

        result = client.api_post("test_endpoint", {"data": "test"})

        assert result.findtext("./value") == "café"

    def test_client_handle_request_status_success(self):
        """Test Client._handle_request_status with successful response."""
        response = Mock(spec=Response)
        response.status_code = 200

        Client._handle_request_status(response)

    def test_client_handle_request_status_accepts_non_200_2xx(self):
        """Test _handle_request_status treats the whole 2xx range as success."""
        response = make_response(204, "")

        Client._handle_request_status(response)

        with pytest.raises(ApiError, match="API request failed with status code 400"):
            Client._handle_request_status(make_response(400, "Bad Request"))

    def test_client_close_closes_session(self):
        """Test Client.close closes the underlying requests session."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.close = Mock()

        client.close()

        client.session.close.assert_called_once_with()

    def test_client_context_manager_closes_session(self):
        """Test context-manager exit closes session and marks client unusable."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.close = Mock()
        client.session.get = Mock()

        with client as managed:
            assert managed is client

        client.session.close.assert_called_once_with()

        with pytest.raises(RuntimeError, match="Client session is closed"):
            client.raw_api_get("users/get_info")

        client.session.get.assert_not_called()

    def test_client_del_closes_session(self):
        """Test Client.__del__ performs best-effort session cleanup."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.close = Mock()

        client.__del__()

        client.session.close.assert_called_once_with()

    def test_client_rejects_requests_after_close(self):
        """Test closed clients reject further request calls."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.get = Mock()

        client.close()

        with pytest.raises(RuntimeError, match="Client session is closed"):
            client.raw_api_get("users/get_info")

        client.session.get.assert_not_called()

    def test_client_handle_request_status_failure(self):
        """Test Client._handle_request_status with failed response."""
        response = make_response(404, "Not Found")

        with pytest.raises(ApiError, match="API request failed with status code 404"):
            Client._handle_request_status(response)

    def test_handle_request_status_xml_error_message(self):
        """XML errors report status, endpoint path, and the LabArchives code."""
        response = make_response(
            400,
            (
                "<error>"
                "<error-code>4547</error-code>"
                "<error-description>not an owner</error-description>"
                "</error>"
            ),
            url=SIGNED_URL,
        )

        with pytest.raises(ApiError) as exc_info:
            Client._handle_request_status(response)

        assert str(exc_info.value) == (
            "API request failed with status code 400 for /api/users/user_access_info"
            ": [4547] not an owner"
        )
        assert exc_info.value.error_code == 4547

    def test_handle_request_status_non_xml_hides_url_and_body(self):
        """A non-XML body echoing the signed URL leaks nothing into the error."""
        response = make_response(
            502, f"<html>Bad gateway for {SIGNED_URL} BODY-MARKER</html>", SIGNED_URL
        )
        response.headers["Content-Type"] = "text/html"

        with pytest.raises(ApiError) as exc_info:
            Client._handle_request_status(response)

        assert str(exc_info.value) == (
            "API request failed with status code 502 for /api/users/user_access_info"
            f": no LabArchives error in response (text/html, {len(response.content)}"
            " bytes)"
        )
        assert exc_info.value.error_code is None

    def test_handle_request_status_non_xml_without_content_type(self):
        """A missing Content-Type header is reported as such."""
        with pytest.raises(ApiError, match=r"\(no Content-Type, 0 bytes\)$"):
            Client._handle_request_status(make_response(500, "", SIGNED_URL))

    @pytest.mark.parametrize(
        ("method", "session_attr", "args", "expected_kwargs"),
        [
            ("raw_api_get", "get", (), {}),
            ("raw_api_post", "post", ({"k": "v"},), {"data": {"k": "v"}}),
            ("stream_api_get", "get", (), {"stream": True}),
            (
                "stream_api_post",
                "post",
                ({"k": "v"},),
                {"data": {"k": "v"}, "stream": True},
            ),
        ],
    )
    def test_transport_failure_raises_transport_error_without_url(
        self,
        method: str,
        session_attr: str,
        args: tuple[object, ...],
        expected_kwargs: dict[str, object],
    ):
        """A transport failure surfaces as TransportError with no signed URL."""
        client = Client(
            "https://api.test.com", "test_akid", "test_password", timeout=12.5
        )
        send = Mock(side_effect=raise_requests_connection_error)
        setattr(client.session, session_attr, send)

        # Kept off the call line: Python 3.13+ tracebacks print the whole
        # multi-line call, which would put these literals in ``rendered``.
        query = {
            "login_or_email": "user@example.com",
            "password": "super-secret-auth-code",
        }
        with pytest.raises(TransportError) as exc_info:
            getattr(client, method)("users/user_access_info", *args, **query)

        exc = exc_info.value
        assert str(exc) == (
            "ConnectionError during request to /api/users/user_access_info"
        )
        assert exc.error_code is None
        assert exc.__cause__ is None
        assert exc.__context__ is None
        rendered = "".join(traceback.format_exception(exc))
        for secret in (
            "super-secret-auth-code",
            "user@example.com",
            "test_akid",
            "sig=",
            "expires=",
            "Max retries",
        ):
            assert secret not in rendered
        assert send.call_args.kwargs == {"timeout": 12.5, **expected_kwargs}

    def test_streaming_response_broken_stream_raises_transport_error(self):
        """A stream broken mid-read raises TransportError and still closes."""
        response = MagicMock(spec=Response)
        response.url = SIGNED_URL

        def chunks(_size: int):
            yield b"chunk-1"
            try:
                raise ProtocolError(f"Connection broken reading {SIGNED_URL}")
            except ProtocolError as e:
                raise ChunkedEncodingError(e) from e

        response.iter_content.side_effect = chunks
        stream = StreamingResponse(response)
        received: list[bytes] = []

        with pytest.raises(TransportError) as exc_info:
            received.extend(stream)

        exc = exc_info.value
        assert received == [b"chunk-1"]
        assert str(exc) == (
            "ChunkedEncodingError while streaming /api/users/user_access_info"
        )
        assert exc.__cause__ is None
        assert exc.__context__ is None
        rendered = "".join(traceback.format_exception(exc))
        for secret in SIGNED_URL_SECRETS:
            assert secret not in rendered
        response.close.assert_called_once()

    def test_streaming_response_consumed_stream_is_not_transport_error(self):
        """Iterating an already-consumed stream is a caller error, not transport."""
        response = MagicMock(spec=Response)
        response.iter_content.side_effect = StreamConsumedError()
        stream = StreamingResponse(response)

        with pytest.raises(StreamConsumedError):
            list(stream)

        response.close.assert_called_once()

    def test_raw_api_get_returns_response(self):
        """Test raw_api_get returns the raw response and calls session.get directly."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = make_response(200, "<users><id>123</id></users>")
        client.session.get = Mock(return_value=response)

        result = client.raw_api_get("users/get_info", uid="123")

        assert result is response
        called_url = client.session.get.call_args.args[0]
        assert "users/get_info" in called_url
        assert "uid=123" in called_url
        assert client.session.get.call_args.kwargs["timeout"] == 60.0

    def test_raw_api_post_returns_response(self):
        """Test raw_api_post returns the raw response and passes the request body."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = make_response(200, "<entries><entry><eid>1</eid></entry></entries>")
        client.session.post = Mock(return_value=response)
        body = {"entry_data": "<p>Hello</p>"}

        result = client.raw_api_post("entries/add_entry", body, pid="123")

        assert result is response
        called_url = client.session.post.call_args.args[0]
        assert "entries/add_entry" in called_url
        assert client.session.post.call_args.kwargs["data"] == body
        assert client.session.post.call_args.kwargs["timeout"] == 60.0

    def test_client_custom_timeout_passed_to_requests(self):
        """Test custom timeout is respected by request methods."""
        client = Client("https://api.test.com", "akid", "pass", timeout=5.0)

        response = make_response(200, "<xml/>")
        client.session.get = Mock(return_value=response)

        client.raw_api_get("test")
        assert client.session.get.call_args.kwargs["timeout"] == 5.0

    def test_default_client_mounts_stock_https_adapter(self):
        """Test the default client keeps requests' stock HTTPS adapter."""
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            client = Client("https://api.test.com", "test_akid", "test_password")

        adapter = https_adapter(client)
        assert type(adapter) is HTTPAdapter
        assert "ssl_context" not in adapter.poolmanager.connection_pool_kw

    def test_ssl_host_bundle_uses_truststore_context(self):
        """Test ssl_host_bundle=True verifies with an unmodified truststore context."""
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            client = Client(
                "https://api.test.com",
                "test_akid",
                "test_password",
                ssl_host_bundle=True,
            )

        adapter = https_adapter(client)
        context = adapter.poolmanager.connection_pool_kw["ssl_context"]
        assert isinstance(context, truststore.SSLContext)
        expected = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT).verify_flags
        assert context.verify_flags == expected

    @pytest.mark.parametrize("strict_cert", [True, False])
    def test_strict_cert_is_deprecated(self, strict_cert: bool):
        """Test passing strict_cert explicitly warns at the caller's line."""
        with pytest.warns(
            DeprecationWarning, match="strict_cert is deprecated"
        ) as record:
            Client(
                "https://api.test.com",
                "test_akid",
                "test_password",
                strict_cert=strict_cert,
            )

        assert "ssl_host_bundle=True" in str(record[0].message)
        assert record[0].filename == __file__

    def test_ssl_host_bundle_ignores_strict_cert(self):
        """Test strict_cert only warns and leaves the truststore context unchanged."""
        with pytest.warns(DeprecationWarning, match="strict_cert is deprecated"):
            client = Client(
                "https://api.test.com",
                "test_akid",
                "test_password",
                strict_cert=False,
                ssl_host_bundle=True,
            )

        adapter = https_adapter(client)
        context = adapter.poolmanager.connection_pool_kw["ssl_context"]
        assert isinstance(context, truststore.SSLContext)
        expected = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT).verify_flags
        assert context.verify_flags == expected

    def test_ssl_host_bundle_context_is_used_through_proxies(self):
        """Test proxied HTTPS connections also verify with the truststore context."""
        client = Client(
            "https://api.test.com",
            "test_akid",
            "test_password",
            ssl_host_bundle=True,
        )

        adapter = https_adapter(client)
        context = adapter.poolmanager.connection_pool_kw["ssl_context"]
        proxy_manager = adapter.proxy_manager_for("http://proxy.test:8080")
        assert proxy_manager.connection_pool_kw["ssl_context"] is context

    def test_strict_cert_true_mounts_stock_https_adapter(self):
        """Test explicit strict_cert=True keeps requests' stock HTTPS adapter."""
        with pytest.warns(DeprecationWarning, match="strict_cert is deprecated"):
            client = Client(
                "https://api.test.com",
                "test_akid",
                "test_password",
                strict_cert=True,
            )

        assert type(https_adapter(client)) is HTTPAdapter

    def test_strict_cert_false_alone_mounts_313_adapter(self):
        """Test strict_cert=False without ssl_host_bundle keeps _313HTTPAdapter."""
        with pytest.warns(DeprecationWarning, match="strict_cert is deprecated"):
            client = Client(
                "https://api.test.com",
                "test_akid",
                "test_password",
                strict_cert=False,
            )

        adapter = https_adapter(client)
        assert type(adapter) is _313HTTPAdapter
        context = adapter.poolmanager.connection_pool_kw["ssl_context"]
        assert not isinstance(context, truststore.SSLContext)
        assert not context.verify_flags & ssl.VERIFY_X509_STRICT

    def test_ssl_host_bundle_without_truststore_raises_import_error(self):
        """Test a missing truststore dependency points at the labapi extra."""
        with (
            patch.dict(sys.modules, {"truststore": None}),
            pytest.raises(ImportError, match=r"labapi\[truststore\]"),
        ):
            Client(
                "https://api.test.com",
                "test_akid",
                "test_password",
                ssl_host_bundle=True,
            )

    def test_raw_api_get_raises_api_error_from_xml_error_body(self):
        """Test raw_api_get surfaces LabArchives XML error payloads."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.get = Mock(
            return_value=make_response(
                500,
                (
                    "<error>"
                    "<error-code>4999</error-code>"
                    "<error-description>Unknown Error</error-description>"
                    "</error>"
                ),
            )
        )

        with pytest.raises(ApiError, match=r"\[4999\] Unknown Error"):
            client.raw_api_get("users/get_info")

    def test_raw_api_get_reads_error_from_xml_wrapper(self):
        """Wrapped LabArchives error payloads retain their error code."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.get = Mock(
            return_value=make_response(
                400,
                (
                    "<notebooks><error>"
                    "<error-code>4547</error-code>"
                    "<error-description>not an owner</error-description>"
                    "</error></notebooks>"
                ),
            )
        )

        with pytest.raises(ApiError, match=r"\[4547\] not an owner") as raised:
            client.raw_api_get("users/get_info")

        assert raised.value.error_code == 4547

    def test_raw_api_get_raises_api_error_with_encoding(self):
        """Test raw_api_get handles XML error payloads with custom encodings correctly."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        # Build response manually to control the exact byte encoding
        response = Response()
        response.status_code = 500
        response.url = "https://api.test.com"
        xml_body = (
            '<?xml version="1.0" encoding="iso-8859-1"?>\n'
            "<error>"
            "<error-code>5000</error-code>"
            "<error-description>Especial café</error-description>"
            "</error>"
        )
        response._content = xml_body.encode("iso-8859-1")
        response.encoding = "iso-8859-1"

        client.session.get = Mock(return_value=response)

        with pytest.raises(ApiError, match=r"\[5000\] Especial café"):
            client.raw_api_get("users/get_info")

    def test_raw_api_get_raises_authentication_error_for_auth_failures(self):
        """Test raw_api_get maps auth-related XML errors to AuthenticationError."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.get = Mock(
            return_value=make_response(
                401,
                (
                    "<error>"
                    "<error-code>4533</error-code>"
                    "<error-description>session timed out</error-description>"
                    "</error>"
                ),
            )
        )

        with pytest.raises(AuthenticationError, match=r"\[4533\] session timed out"):
            client.raw_api_get("users/get_info")

    def test_api_get_parses_xml_response(self):
        """Test api_get parses successful XML responses into Elements."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.get = Mock(
            return_value=make_response(200, "<users><id>123</id></users>")
        )

        tree = client.api_get("users/get_info")

        assert tree.tag == "users"
        assert tree.findtext("./id") == "123"

    def test_api_get_raises_on_malformed_xml(self):
        """Test api_get propagates XML parse failures for malformed responses."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.get = Mock(return_value=make_response(200, "<users>"))

        with pytest.raises(XMLSyntaxError):
            client.api_get("users/get_info")

    def test_api_post_parses_xml_response(self):
        """Test api_post parses successful XML responses into Elements."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.post = Mock(
            return_value=make_response(200, "<entry><eid>123</eid></entry>")
        )

        tree = client.api_post("entries/add_entry", {"entry_data": "<p>Hello</p>"})

        assert tree.tag == "entry"
        assert tree.findtext("./eid") == "123"

    def test_api_post_raises_on_malformed_xml(self):
        """Test api_post propagates XML parse failures for malformed responses."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        client.session.post = Mock(return_value=make_response(200, "<entry>"))

        with pytest.raises(XMLSyntaxError):
            client.api_post("entries/add_entry", {"entry_data": "<p>Hello</p>"})

    def test_default_authenticate_uses_loopback_callback_url(self):
        """Test interactive auth passes the same loopback callback URL to the collector."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        generate_auth_url = Mock(return_value="https://auth.test/url")
        auth_response_collector = MagicMock()
        auth_response_collector.__enter__.return_value = auth_response_collector
        auth_response_collector.wait.return_value = Mock(spec=User)

        with (
            patch.object(client, "generate_auth_url", generate_auth_url),
            patch.object(
                client,
                "collect_auth_response",
                return_value=auth_response_collector,
            ) as collect_auth_response_factory,
            patch("labapi.client.token_urlsafe", return_value="test-token"),
            patch("labapi.client.detect_default_browser", return_value="terminal"),
        ):
            result = client.default_authenticate()

        assert result is auth_response_collector.wait.return_value
        generate_auth_url.assert_called_once_with(
            "http://127.0.0.1:8089/auth/test-token/"
        )
        collect_auth_response_factory.assert_called_once_with(
            port=8089,
            callback_path="/auth/test-token/",
            timeout=300.0,
        )
        auth_response_collector.__enter__.assert_called_once_with()
        auth_response_collector.wait.assert_called_once_with()
        auth_response_collector.__exit__.assert_called_once()

    def test_default_authenticate_accepts_custom_callback_port(self):
        """Test interactive auth forwards a caller-provided callback port."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        generate_auth_url = Mock(return_value="https://auth.test/url")
        auth_response_collector = MagicMock()
        auth_response_collector.__enter__.return_value = auth_response_collector
        auth_response_collector.wait.return_value = Mock(spec=User)

        with (
            patch.object(client, "generate_auth_url", generate_auth_url),
            patch.object(
                client,
                "collect_auth_response",
                return_value=auth_response_collector,
            ) as collect_auth_response_factory,
            patch("labapi.client.token_urlsafe", return_value="test-token"),
            patch("labapi.client.detect_default_browser", return_value="terminal"),
        ):
            result = client.default_authenticate(port=9001, timeout=90.0)

        assert result is auth_response_collector.wait.return_value
        generate_auth_url.assert_called_once_with(
            "http://127.0.0.1:9001/auth/test-token/"
        )
        collect_auth_response_factory.assert_called_once_with(
            port=9001,
            callback_path="/auth/test-token/",
            timeout=90.0,
        )

    def test_authenticate_repackages_importerror_from_browser_setup(self):
        """Test ImportError during browser setup is repackaged with builtin-auth instructions."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        with (
            patch("labapi.client.detect_default_browser", return_value="chrome"),
            patch.dict("sys.modules", {"selenium.webdriver": None}),
            pytest.raises(ImportError, match="builtin-auth dependencies are required"),
        ):
            client.default_authenticate()

    def test_authenticate_propagates_importerror_from_wait(self):
        """Test ImportError from the wait block is NOT repackaged."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        auth_response_collector = MagicMock()
        auth_response_collector.__enter__.return_value = auth_response_collector
        auth_response_collector.wait.side_effect = ImportError("Deep unrelated error")

        with (
            patch("labapi.client.detect_default_browser", return_value="terminal"),
            patch.object(
                client, "collect_auth_response", return_value=auth_response_collector
            ),
        ):
            with pytest.raises(ImportError, match="Deep unrelated error") as exc_info:
                client.default_authenticate()

            assert "builtin-auth dependencies" not in str(exc_info.value)

    def test_default_authenticate_does_not_warn_when_terminal_is_explicit(self, capsys):
        """Test no warning is shown when terminal auth is explicitly configured."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        generate_auth_url = Mock(return_value="https://auth.test/url")
        auth_response_collector = MagicMock()
        auth_response_collector.__enter__.return_value = auth_response_collector
        auth_response_collector.wait.return_value = Mock(spec=User)

        with (
            patch.object(client, "generate_auth_url", generate_auth_url),
            patch.object(
                client,
                "collect_auth_response",
                return_value=auth_response_collector,
            ),
            patch("labapi.client.token_urlsafe", return_value="test-token"),
            patch("labapi.client.detect_default_browser", return_value="terminal"),
        ):
            client.default_authenticate()

        captured = capsys.readouterr()
        assert "WARNING: No compatible browser detected" not in captured.out
        assert "Open authentication URL in your browser:" in captured.out
        assert "https://auth.test/url" in captured.out

    def test_default_authenticate_binds_listener_before_printing_auth_url(self):
        """Test terminal fallback is printed only after the callback listener binds."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        generate_auth_url = Mock(return_value="https://auth.test/url")
        events: list[str] = []
        auth_response_collector = MagicMock()
        auth_response_collector.__enter__.side_effect = lambda: (
            events.append("bind"),
            auth_response_collector,
        )[1]
        auth_response_collector.wait.return_value = Mock(spec=User)
        auth_response_collector.wait.side_effect = lambda: (
            events.append("wait"),
            auth_response_collector.wait.return_value,
        )[1]

        with (
            patch.object(client, "generate_auth_url", generate_auth_url),
            patch.object(
                client,
                "collect_auth_response",
                return_value=auth_response_collector,
            ),
            patch("labapi.client.token_urlsafe", return_value="test-token"),
            patch("labapi.client.detect_default_browser", return_value="terminal"),
            patch(
                "builtins.print",
                side_effect=lambda *_args, **_kwargs: events.append("print"),
            ),
        ):
            client.default_authenticate()

        assert events.index("bind") < events.index("print")
        assert events.index("print") < events.index("wait")

    def test_default_authenticate_warns_when_browser_cleanup_fails(self):
        """Test browser cleanup failures do not mask successful authentication."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        auth_response_collector = MagicMock()
        auth_response_collector.__enter__.return_value = auth_response_collector
        auth_response_collector.wait.return_value = Mock(spec=User)
        driver = MagicMock()
        driver.quit.side_effect = RuntimeError("quit failed")
        webdriver = MagicMock()
        webdriver.Chrome.return_value = driver

        with (
            patch.object(
                client,
                "generate_auth_url",
                return_value="https://auth.test/url",
            ),
            patch.object(
                client,
                "collect_auth_response",
                return_value=auth_response_collector,
            ),
            patch("labapi.client.token_urlsafe", return_value="test-token"),
            patch("labapi.client.detect_default_browser", return_value="chrome"),
            patch.dict(
                "sys.modules",
                {
                    "selenium": MagicMock(webdriver=webdriver),
                    "selenium.webdriver": webdriver,
                },
            ),
            pytest.warns(
                RuntimeWarning,
                match="Failed to close authentication browser driver",
            ),
        ):
            result = client.default_authenticate()

        assert result is auth_response_collector.wait.return_value
        driver.quit.assert_called_once_with()

    def test_collect_auth_response_binds_loopback_callback_listener(self):
        """Test auth callback collector binds the expected loopback listener."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        bind_info: dict[str, object] = {}

        class FakeTCPServer:
            def __init__(self, server_address, _handler_cls):
                bind_info["server_address"] = server_address
                self.timeout = None

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                return False

            def server_close(self):
                bind_info["closed"] = True

        with (
            patch("labapi.client.TCPServer", FakeTCPServer),
            client.collect_auth_response() as auth_response_collector,
        ):
            assert hasattr(auth_response_collector, "wait")
            assert bind_info["server_address"] == ("127.0.0.1", 8089)

        assert bind_info["closed"] is True

    def test_collect_auth_response_accepts_custom_callback_port(self):
        """Test auth callback collector can bind a caller-provided port."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        bind_info: dict[str, object] = {}

        class FakeTCPServer:
            def __init__(self, server_address, _handler_cls):
                bind_info["server_address"] = server_address
                self.timeout = None

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                return False

            def server_close(self):
                bind_info["closed"] = True

        with (
            patch("labapi.client.TCPServer", FakeTCPServer),
            client.collect_auth_response(port=9001) as auth_response_collector,
        ):
            assert hasattr(auth_response_collector, "wait")
            assert bind_info["server_address"] == ("127.0.0.1", 9001)

        assert bind_info["closed"] is True

    def test_collect_auth_response_requires_context_manager(self):
        """Test auth callback collector must be entered before waiting."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        auth_response_collector = client.collect_auth_response()

        with pytest.raises(
            RuntimeError,
            match="before waiting for a callback",
        ):
            auth_response_collector.wait()

    @pytest.mark.parametrize("timeout", [0.0, -1.0])
    def test_collect_auth_response_rejects_non_positive_timeout(self, timeout: float):
        """Test callback collectors reject non-positive timeout values."""
        client = Client("https://api.test.com", "test_akid", "test_password")

        with pytest.raises(ValueError, match="timeout must be positive"):
            client.collect_auth_response(timeout=timeout)

    def test_collect_auth_response_sets_timeout_from_remaining_time(self):
        """Test callback wait uses remaining timeout duration before blocking."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        observed_timeouts: list[float | None] = []

        class FakeTCPServer:
            def __init__(self, _server_address, _handler_cls):
                self.timeout: float | None = None

            def handle_request(self):
                observed_timeouts.append(self.timeout)

            def server_close(self):
                pass

        with (
            patch("labapi.client.TCPServer", FakeTCPServer),
            patch("labapi.client.monotonic", side_effect=[100.0, 100.09, 100.11]),
            client.collect_auth_response(timeout=0.1) as auth_response_collector,
            pytest.raises(AuthenticationError, match="Timed out"),
        ):
            auth_response_collector.wait()

        assert observed_timeouts == [pytest.approx(0.01)]

    def test_collect_auth_response_ignores_invalid_callbacks_until_valid(self):
        """Test auth callback collector ignores stray requests until the expected callback arrives."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        login = Mock(return_value=Mock(spec=User))
        port = reserve_local_port()
        result: dict[str, User] = {}
        errors: list[BaseException] = []

        def run_collect_auth_response() -> None:
            try:
                with client.collect_auth_response(
                    port=port,
                    callback_path="/expected/",
                    timeout=2.0,
                ) as auth_response_collector:
                    result["user"] = auth_response_collector.wait()
            # TODO(BLE001): intentional broad catch — capture any error raised in the worker thread for later assertion; narrow if a specific type becomes known.
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with patch.object(client, "login", login):
            thread = Thread(target=run_collect_auth_response, daemon=True)
            thread.start()
            wait_for_local_listener(port)

            status, _ = local_get(port, "/unexpected/?auth_code=bad&email=bad")
            assert status == 404

            status, _ = local_get(port, "/expected/")
            assert status == 400

            status, _ = local_get(
                port,
                "/expected/?auth_code=good-code&email=user%40example.com",
            )
            assert status == 200

            thread.join(timeout=5)

        assert not thread.is_alive()
        assert not errors
        assert result["user"] is login.return_value
        login.assert_called_once_with("user@example.com", "good-code")

    def test_collect_auth_response_rejects_head_request(self):
        """Test auth callback collector rejects HEAD requests with 501."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        errors: list[BaseException] = []

        # Bind here, not in the worker thread, and on a port the OS picks: the
        # listener is up before the request is sent, with no port to reserve,
        # no probe connections, and a bind failure raised in the test itself.
        with client.collect_auth_response(
            port=0, callback_path="/expected/", timeout=10.0
        ) as collector:
            httpd = collector._httpd
            assert httpd is not None
            port = httpd.server_address[1]

            def run_wait() -> None:
                try:
                    collector.wait()
                # TODO(BLE001): intentional broad catch — capture any error raised in the worker thread for later assertion; narrow if a specific type becomes known.
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            thread = Thread(target=run_wait, daemon=True)
            thread.start()

            connection = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                connection.request("HEAD", "/pyproject.toml")
                response = connection.getresponse()
                assert response.status == 501
                response.read()
            finally:
                connection.close()

            # End the wait with an error callback instead of running out its
            # timeout, so the server cannot shut down while the HEAD is in flight.
            status, _ = local_get(port, "/expected/?error=done")
            assert status == 200
            thread.join(timeout=5)

        assert not thread.is_alive()
        assert [type(error) for error in errors] == [AuthenticationError]

    def test_collect_auth_response_returns_text_plain_to_prevent_xss(self):
        """Test auth callback collector responds with text/plain to prevent XSS."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        login = Mock(return_value=Mock(spec=User))
        port = reserve_local_port()

        def run_collect_auth_response() -> None:
            try:
                with client.collect_auth_response(
                    port=port,
                    callback_path="/expected/",
                    timeout=2.0,
                ) as auth_response_collector:
                    auth_response_collector.wait()
            # TODO(BLE001): intentional broad catch — capture any error raised in the worker thread for later assertion; narrow if a specific type becomes known.
            except BaseException:  # noqa: BLE001, S110
                pass

        with patch.object(client, "login", login):
            thread = Thread(target=run_collect_auth_response, daemon=True)
            thread.start()
            wait_for_local_listener(port)

            connection = HTTPConnection("127.0.0.1", port, timeout=2)
            connection.request("GET", "/expected/?error=<script>alert('xss')</script>")
            response = connection.getresponse()

            assert response.status == 200
            assert response.getheader("Content-Type") == "text/plain"
            body = response.read().decode("utf-8")
            assert "<script>alert('xss')</script>" in body

            connection.close()
            thread.join(timeout=5)

    def test_collect_auth_response_drops_stalled_connection_and_still_succeeds(self):
        """Test a connection that never finishes its request is dropped, not left open forever."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        login = Mock(return_value=Mock(spec=User))
        port = reserve_local_port()
        result: dict[str, User] = {}
        errors: list[BaseException] = []

        def run_collect_auth_response() -> None:
            try:
                with client.collect_auth_response(
                    port=port,
                    callback_path="/expected/",
                    timeout=5.0,
                ) as auth_response_collector:
                    result["user"] = auth_response_collector.wait()
            # TODO(BLE001): intentional broad catch — capture any error raised in the worker thread for later assertion; narrow if a specific type becomes known.
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with (
            patch("labapi.client._AUTH_CALLBACK_CONNECTION_TIMEOUT", 0.2),
            patch.object(client, "login", login),
        ):
            thread = Thread(target=run_collect_auth_response, daemon=True)
            thread.start()
            wait_for_local_listener(port)

            # Connect and send an incomplete request line, then go silent —
            # this simulates a stray/slow client that never completes its
            # request. Without a per-connection read timeout on the handler,
            # this would block the handler (and the overall auth wait)
            # indefinitely.
            stalled_socket = socket.create_connection(("127.0.0.1", port), timeout=2)
            try:
                stalled_socket.sendall(b"GET ")
                start = monotonic()
                stalled_socket.settimeout(2)
                # The server must close the connection once its bounded
                # per-connection timeout elapses, well before our 2s guard.
                assert stalled_socket.recv(1) == b""
                assert monotonic() - start < 2.0
            finally:
                stalled_socket.close()

            # The accept loop must still be alive afterwards, and the
            # legitimate callback must still succeed within the overall
            # auth timeout.
            status, _ = local_get(
                port,
                "/expected/?auth_code=good-code&email=user%40example.com",
            )
            assert status == 200

            thread.join(timeout=5)

        assert not thread.is_alive()
        assert not errors
        assert result["user"] is login.return_value
        login.assert_called_once_with("user@example.com", "good-code")

    def test_collect_auth_response_records_code_when_response_write_fails(self):
        """Regression (#372): a valid auth code is recorded even when writing the browser response raises."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        login = Mock(return_value=Mock(spec=User))
        port = reserve_local_port()
        result: dict[str, object] = {}
        errors: list[BaseException] = []

        def run_collect_auth_response() -> None:
            try:
                with client.collect_auth_response(
                    port=port,
                    callback_path="/expected/",
                    timeout=2.0,
                ) as auth_response_collector:
                    httpd = auth_response_collector._httpd
                    assert httpd is not None
                    # Simulate the browser resetting the connection: the response
                    # write fails after the callback query has been parsed.
                    with patch.object(
                        httpd.RequestHandlerClass,
                        "_write_response",
                        side_effect=BrokenPipeError("browser reset the connection"),
                    ):
                        user = auth_response_collector.wait()
                    result["auth_code"] = auth_response_collector._auth_code
                    result["email"] = auth_response_collector._email
                    result["user"] = user
            # TODO(BLE001): intentional broad catch — capture any error raised in the worker thread for later assertion; narrow if a specific type becomes known.
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        with patch.object(client, "login", login):
            thread = Thread(target=run_collect_auth_response, daemon=True)
            thread.start()
            wait_for_local_listener(port)

            # The server never writes a response (the write raises), so the
            # client sees a dropped connection; that is expected here.
            with contextlib.suppress(OSError):
                local_get(
                    port,
                    "/expected/?auth_code=good-code&email=user%40example.com",
                )

            thread.join(timeout=5)

        assert not thread.is_alive()
        assert not errors
        assert result["auth_code"] == "good-code"
        assert result["email"] == "user@example.com"
        assert result["user"] is login.return_value
        login.assert_called_once_with("user@example.com", "good-code")

    def test_stream_api_get_yields_chunks_and_returns_response(self):
        """Test stream_api_get yields streamed chunks and returns the response."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = MagicMock(spec=Response)
        response.status_code = 200
        response.headers = {"Content-Type": "application/octet-stream"}
        response.iter_content.return_value = [b"chunk-1", b"chunk-2"]
        client.session.get = Mock(return_value=response)

        stream = client.stream_api_get("attachments/download", eid="123")
        chunks = list(stream)

        assert chunks == [b"chunk-1", b"chunk-2"]
        assert stream.response is response
        assert stream.headers == {"Content-Type": "application/octet-stream"}
        assert client.session.get.call_args.kwargs["timeout"] == 60.0

    def test_stream_api_get_raises_api_error_before_yielding_chunks(self):
        """Test stream_api_get raises before yielding when the response is not OK."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = MagicMock(spec=Response)
        response.status_code = 404
        response.url = "https://api.test.com/api/attachments/download"
        response.headers = {}
        response.iter_content.return_value = [b"Not Found"]
        client.session.get = Mock(return_value=response)

        with pytest.raises(
            ApiError, match="API request failed with status code 404"
        ) as exc_info:
            client.stream_api_get("attachments/download", eid="123")

        # The body is counted, never echoed.
        assert "Not Found" not in str(exc_info.value)
        assert "9 bytes" in str(exc_info.value)
        response.iter_content.assert_called_once()
        response.close.assert_called_once()

    def test_stream_api_post_raises_api_error_and_closes_response(self):
        """Test stream_api_post closes failed streamed responses before raising."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = MagicMock(spec=Response)
        response.status_code = 500
        response.url = "https://api.test.com/api/attachments/upload"
        response.headers = {}
        response.iter_content.return_value = [b"Internal Server Error"]
        client.session.post = Mock(return_value=response)

        with pytest.raises(
            ApiError, match="API request failed with status code 500"
        ) as exc_info:
            client.stream_api_post(
                "attachments/upload", {"entry_data": "test"}, eid="1"
            )

        assert "Internal Server Error" not in str(exc_info.value)
        assert "21 bytes" in str(exc_info.value)
        response.iter_content.assert_called_once()
        response.close.assert_called_once()

    def test_stream_api_get_caps_large_streamed_error_body(self):
        """Test a large streamed error body is capped rather than fully buffered."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = MagicMock(spec=Response)
        response.status_code = 500
        response.url = "https://api.test.com/api/attachments/download"
        response.headers = {}

        # A body far larger than any sane in-memory cap (~780 MiB total).
        huge_body = iter([b"x" * 8192] * 100_000)
        response.iter_content.return_value = huge_body
        client.session.get = Mock(return_value=response)

        with pytest.raises(ApiError, match="API request failed with status code 500"):
            client.stream_api_get("attachments/download", eid="123")

        # Only enough chunks to reach the cap were pulled from the stream.
        assert len(list(huge_body)) > 99_900
        response.close.assert_called_once()

    def test_stream_api_get_raises_api_error_from_small_streamed_error_body(self):
        """Test a normal small streamed error body still yields a precise ApiError."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = MagicMock(spec=Response)
        response.status_code = 500
        response.url = "https://api.test.com/api/attachments/download"
        response.iter_content.return_value = [
            b"<error><error-code>4999</error-code>",
            b"<error-description>Unknown Error</error-description></error>",
        ]
        client.session.get = Mock(return_value=response)

        with pytest.raises(ApiError, match=r"\[4999\] Unknown Error"):
            client.stream_api_get("attachments/download", eid="123")

        response.close.assert_called_once()

    def test_stream_api_post_returns_streaming_response(self):
        """Test stream_api_post returns an iterable wrapper with the response."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = MagicMock(spec=Response)
        response.status_code = 200
        response.iter_content.return_value = [b"chunk-1", b"chunk-2"]
        client.session.post = Mock(return_value=response)

        stream = client.stream_api_post(
            "attachments/upload", {"entry_data": "test"}, eid="123"
        )
        chunks = list(stream)

        assert chunks == [b"chunk-1", b"chunk-2"]
        assert stream.response is response

    def test_streaming_response_closes_after_iteration(self):
        """Test StreamingResponse closes the response when iteration completes."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = MagicMock(spec=Response)
        response.status_code = 200
        response.iter_content.return_value = [b"chunk-1"]
        client.session.get = Mock(return_value=response)

        stream = client.stream_api_get("attachments/download", eid="123")
        assert list(stream) == [b"chunk-1"]

        response.close.assert_called_once()

    def test_streaming_response_supports_context_manager(self):
        """Test StreamingResponse can be used as a context manager."""
        client = Client("https://api.test.com", "test_akid", "test_password")
        response = MagicMock(spec=Response)
        response.status_code = 200
        response.iter_content.return_value = [b"chunk-1"]
        client.session.get = Mock(return_value=response)

        with client.stream_api_get("attachments/download", eid="123") as stream:
            assert list(stream) == [b"chunk-1"]
            assert stream.response is response
        # Closing is idempotent even though both iterator and context manager clean up.
        response.close.assert_called_once()

    def test_streaming_response_getattr_no_recursion_without_response(self):
        """__getattr__ raises AttributeError (not RecursionError) when _response is unset."""
        orphan = StreamingResponse.__new__(StreamingResponse)
        with pytest.raises(AttributeError):
            _ = orphan.headers  # would RecursionError before the guard

        stream = StreamingResponse(make_response(200, "body"))
        assert copy.copy(stream).status_code == 200

    def test_client_initialization_with_params(self):
        """Test Client initializes correctly with explicit parameters."""
        client = Client("https://test.api/", "test_akid", "test_akpass")
        assert client._akid == "test_akid"  # pyright: ignore[reportPrivateUsage]
        assert client._base_url == "https://test.api/"  # pyright: ignore[reportPrivateUsage]

    def test_client_web_url_override(self):
        """Test Client accepts an explicit Web UI URL for custom API hosts."""
        client = Client(
            "https://api.example.com/api",
            "test_akid",
            "test_akpass",
            web_url="https://notebooks.example.com/eln/",
        )
        assert client.web_url == "https://notebooks.example.com/eln"

    def test_client_web_url_requires_override_for_unknown_api_host(self):
        """Test Client rejects unknown API hosts when a Web UI URL is requested."""
        client = Client("https://api.example.com", "test_akid", "test_akpass")
        with pytest.raises(ValueError, match="pass web_url explicitly"):
            _ = client.web_url

    @pytest.mark.parametrize(
        "web_url",
        [
            "not-a-url",
            "https://notebooks.example.com/?preview=true",
            "https://notebooks.example.com/#overview",
        ],
    )
    def test_client_rejects_invalid_web_url(self, web_url):
        """Test Client validates explicit Web UI base URLs."""
        with pytest.raises(ValueError, match="Invalid web_url"):
            Client(
                "https://api.example.com",
                "test_akid",
                "test_akpass",
                web_url=web_url,
            )

    def test_client_initialization_warns_on_query_parameters(self):
        """Test Client warns when initialized with a base_url containing query parameters."""
        with pytest.warns(
            UserWarning,
            match=r"Query parameters in base URL will be ignored: \?drop=me",
        ):
            client = Client("https://test.api/api?drop=me", "test_akid", "test_akpass")
        assert client._base_url == "https://test.api/api?drop=me"  # pyright: ignore[reportPrivateUsage]

    def test_construct_url_drops_fragments(self):
        """Test construct_url strips fragments from the base URL."""
        client = Client("https://test.api/api#fragment", "test_akid", "test_akpass")
        url = client.construct_url("test_method", {"param": "val"})
        assert "#fragment" not in url
        assert url.startswith("https://test.api/api/api/test_method?")

    def test_client_initialization_rejects_non_http_scheme(self):
        """Test Client initialization rejects unsupported base URL schemes."""
        with pytest.raises(
            AuthenticationError, match="expected a full HTTP\\(S\\) URL"
        ):
            Client("ftp://api.test.com", "test_akid", "test_password")

    def test_client_initialization_rejects_malformed_base_url(self):
        """Test Client initialization rejects malformed base URLs."""
        with pytest.raises(AuthenticationError, match="LABAPI_API_URL/base_url"):
            Client("not-a-url", "test_akid", "test_password")

    def test_client_initialization_from_env_vars(self, monkeypatch):
        """Test Client initialization reads from environment variables."""
        monkeypatch.setenv("LABAPI_ACCESS_KEYID", "test_akid")
        monkeypatch.setenv("LABAPI_ACCESS_PWD", "test_password")
        monkeypatch.delenv("LABAPI_API_URL", raising=False)
        monkeypatch.delenv("API_URL", raising=False)

        client = Client()

        assert client._akid == "test_akid"
        assert client._base_url == "https://api.labarchives.com"

    def test_client_initialization_falls_back_to_deprecated_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test Client initialization reads a deprecated name and warns."""
        monkeypatch.delenv("LABAPI_ACCESS_KEYID", raising=False)
        monkeypatch.setenv("ACCESS_KEYID", "old_akid")
        monkeypatch.setenv("LABAPI_ACCESS_PWD", "test_password")
        monkeypatch.delenv("LABAPI_API_URL", raising=False)
        monkeypatch.delenv("API_URL", raising=False)

        with pytest.warns(
            DeprecationWarning,
            match="The ACCESS_KEYID environment variable is deprecated; "
            "use LABAPI_ACCESS_KEYID instead",
        ):
            client = Client()

        assert client._akid == "old_akid"

    def test_client_initialization_loads_dotenv_when_values_are_missing(
        self, monkeypatch
    ):
        """Test Client initialization can populate credentials via python-dotenv."""
        mock_dotenv = MagicMock()

        def populate_env():
            monkeypatch.setenv("LABAPI_ACCESS_KEYID", "dotenv_akid")
            monkeypatch.setenv("LABAPI_ACCESS_PWD", "dotenv_password")

        mock_dotenv.load_dotenv.side_effect = populate_env
        monkeypatch.delenv("LABAPI_API_URL", raising=False)
        monkeypatch.delenv("LABAPI_ACCESS_KEYID", raising=False)
        monkeypatch.delenv("LABAPI_ACCESS_PWD", raising=False)
        monkeypatch.delenv("API_URL", raising=False)
        monkeypatch.delenv("ACCESS_KEYID", raising=False)
        monkeypatch.delenv("ACCESS_PWD", raising=False)
        monkeypatch.setattr("labapi.util.env._loaded", False)

        with patch.dict("sys.modules", {"dotenv": mock_dotenv}):
            client = Client()

        assert client._akid == "dotenv_akid"
        assert client._base_url == "https://api.labarchives.com"
        mock_dotenv.load_dotenv.assert_called_once_with()

    @pytest.mark.skipif(
        not getenv("LABAPI_ACCESS_KEYID"), reason="Environment variables not set"
    )
    def test_client_initialization_from_dotenv(self):
        """Test Client initialization falls back to .env file."""
        client = Client()
        assert client._base_url is not None
        assert client._akid is not None


class TestClientIntegration:
    """Integration tests with MockClient and real objects."""

    def test_client_login_creates_user(self, client):
        """Test Client.login creates User with notebooks from API response."""
        client.api_response = client.xml(
            "users",
            client.xml("fullname", "Test User"),
            client.xml("id", "user_test_id"),
            client.bool_xml("auto-login-allowed", False),
            client.xml("request"),
            client.xml(
                "notebooks",
                client.notebook_xml("nb1", "Notebook 1"),
                type="array",
            ),
        )

        user = client.login("test@example.com", "authcode123")

        assert isinstance(user, User)
        assert user.id == "user_test_id"
        assert len(user.notebooks) == 1

        api_call = client.pop_api_call()
        assert api_call[0] == "users/user_access_info"
        assert api_call[1]["login_or_email"] == "test@example.com"
        assert api_call[1]["password"] == "authcode123"

    def test_client_login_keeps_notebook_without_is_default(self, client):
        """A notebook missing is-default is kept, defaulting is_default to False."""
        client.api_response = client.xml(
            "users",
            client.xml("id", "uid"),
            client.xml(
                "notebooks",
                client.xml(
                    "notebook",
                    client.xml("name", "No Default"),
                    client.xml("id", "nb1"),
                ),
                type="array",
            ),
        )

        user = client.login("e@x.com", "code")

        assert len(user.notebooks) == 1
        notebook = user.notebooks.all_values()[0]
        assert notebook.name == "No Default"
        assert notebook.is_default is False

        client.pop_api_call()

    def test_mock_client_xml_builder_supports_nested_responses(self, client):
        """Test MockClient XML builders create nested responses without raw strings."""
        client.api_response = client.entries_response(
            client.entry_xml(
                "entry_1",
                part_type="text entry",
                entry_data="<p>Hello</p>",
            )
        )

        response = client.api_get("tree_tools/get_entries_for_page")

        assert response.findtext("./entry/eid") == "entry_1"
        assert response.findtext("./entry/part-type") == "text entry"
        assert response.findtext("./entry/entry-data") == "<p>Hello</p>"

        api_call = client.pop_api_call()
        assert api_call[0] == "tree_tools/get_entries_for_page"

    def test_mock_client_xml_builder_rejects_mixed_content(self, client):
        """Test MockClient.xml fails fast on invalid mixed-content input."""
        with pytest.raises(
            TypeError,
            match="cannot mix text content with child elements",
        ):
            client.xml("entry", "text", client.xml("child"))
