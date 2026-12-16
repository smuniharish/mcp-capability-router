from __future__ import annotations

from datetime import UTC, datetime, timedelta
from email.utils import format_datetime

import anyio
import httpx2
import pytest
from fastmcp import exceptions as fastmcp_errors
from mcp import types
from mcp.shared.exceptions import MCPError

from mcp_capability_router import (
    AuthenticationError,
    AuthorizationError,
    InvalidRequestError,
    PromptRetrievalError,
    ProtocolError,
    RateLimitError,
    ResourceReadError,
    ServerConnectionError,
    ServerError,
    ServerUnavailableError,
    ToolExecutionError,
)
from mcp_capability_router._internal.translation import (
    record_http_failure,
    redact_secrets,
    retry_after,
    translate_error,
    translated,
)


def status_error(status: int, headers: dict[str, str] | None = None) -> httpx2.HTTPStatusError:
    request = httpx2.Request("POST", "https://example.com/mcp")
    response = httpx2.Response(status, request=request, headers=headers)
    return httpx2.HTTPStatusError(f"status {status}", request=request, response=response)


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (fastmcp_errors.ToolError("t"), ToolExecutionError),
        (fastmcp_errors.ResourceError("r"), ResourceReadError),
        (fastmcp_errors.PromptError("p"), PromptRetrievalError),
        (fastmcp_errors.AuthorizationError("a"), AuthorizationError),
        (fastmcp_errors.NotFoundError("n"), InvalidRequestError),
        (fastmcp_errors.ValidationError("v"), InvalidRequestError),
        (fastmcp_errors.DisabledError("d"), InvalidRequestError),
        (MCPError(types.INVALID_PARAMS, "bad"), InvalidRequestError),
        (MCPError(types.METHOD_NOT_FOUND, "no"), InvalidRequestError),
        (MCPError(types.PARSE_ERROR, "parse"), ProtocolError),
        (MCPError(types.UNSUPPORTED_PROTOCOL_VERSION, "old"), ProtocolError),
        (MCPError(types.CONNECTION_CLOSED, "closed"), ServerConnectionError),
        (MCPError(types.REQUEST_TIMEOUT, "slow"), TimeoutError),
        (MCPError(types.INTERNAL_ERROR, "oops"), ServerError),
        (status_error(401), AuthenticationError),
        (status_error(403), AuthorizationError),
        (status_error(408), TimeoutError),
        (status_error(429), RateLimitError),
        (status_error(503), ServerUnavailableError),
        (status_error(404), ProtocolError),
        (status_error(400), InvalidRequestError),
        (httpx2.ReadTimeout("slow"), TimeoutError),
        (TimeoutError("slow"), TimeoutError),
        (httpx2.ConnectError("refused"), ServerConnectionError),
        (anyio.BrokenResourceError(), ServerConnectionError),
        (anyio.ClosedResourceError(), ServerConnectionError),
        (anyio.EndOfStream(), ServerConnectionError),
        (FileNotFoundError("missing"), ServerConnectionError),
    ],
)
def test_translates_known_errors(error: Exception, expected: type[Exception]) -> None:
    translated_error = translate_error(error)
    assert type(translated_error) is expected
    assert str(translated_error)


def test_router_errors_and_unknown_errors_pass_through() -> None:
    error = ToolExecutionError("x")
    assert translate_error(error) is error
    unknown = KeyError("x")
    assert translate_error(unknown) is unknown


def test_searches_the_cause_chain_and_survives_cycles() -> None:
    def connect() -> None:
        try:
            raise httpx2.ConnectError("refused")
        except httpx2.ConnectError as cause:
            raise RuntimeError("Client failed to connect") from cause

    with pytest.raises(RuntimeError) as raised:
        connect()
    assert isinstance(translate_error(raised.value), ServerConnectionError)

    first, second = RuntimeError("a"), RuntimeError("b")
    first.__context__ = second
    second.__context__ = first
    assert translate_error(first) is first


async def test_translated_awaits_and_rewrites_errors() -> None:
    async def value() -> int:
        return 3

    async def failing() -> None:
        raise fastmcp_errors.ToolError("boom")

    async def unknown() -> None:
        raise KeyError("x")

    assert await translated(value()) == 3
    with pytest.raises(ToolExecutionError, match="boom") as raised:
        await translated(failing())
    assert isinstance(raised.value.__cause__, fastmcp_errors.ToolError)
    with pytest.raises(KeyError):
        await translated(unknown())


def test_keeps_url_credentials_out_of_transport_errors() -> None:
    url = "https://user:s3cr3t@mcp.example.com/mcp?api_key=s3cr3t#top"
    request = httpx2.Request("GET", url)
    response = httpx2.Response(401, request=request)
    error = httpx2.HTTPStatusError(
        f"Unauthorized for url '{url}'", request=request, response=response
    )
    message = str(translate_error(error))
    assert "s3cr3t" not in message
    assert "'https://mcp.example.com/mcp'" in message
    connect = httpx2.ConnectError(f"cannot reach {url}")
    assert str(translate_error(connect)) == "cannot reach https://mcp.example.com/mcp"
    assert (
        redact_secrets("see http://host/path and ws://a@b?c=d") == "see http://host/path and ws://b"
    )
    assert str(translate_error(OSError())) == "OSError"


def test_reads_the_delay_that_a_server_asks_for() -> None:
    later = format_datetime(datetime.now(UTC) + timedelta(seconds=30), usegmt=True)
    naive = format_datetime(datetime(2000, 1, 1))  # noqa: DTZ001 - an HTTP date in "-0000"
    assert retry_after({"retry-after": "7"}) == 7.0
    assert 25 < (retry_after({"retry-after": later}) or 0) <= 30
    assert retry_after({"retry-after": naive}) == 0.0
    assert retry_after({"retry-after": "soon"}) is None
    assert retry_after({}) is None
    error = translate_error(status_error(429, {"Retry-After": "3"}))
    assert isinstance(error, RateLimitError)
    assert error.retry_after == 3.0
    unavailable = translate_error(status_error(503))
    assert isinstance(unavailable, ServerUnavailableError)
    assert unavailable.retry_after is None


@pytest.mark.parametrize("header", ["", "-1", "1.5", "²", "nan", "inf", "9" * 400])
def test_invalid_retry_after_headers_are_ignored(header: str) -> None:
    assert retry_after({"retry-after": header}) is None


async def test_failed_http_replies_explain_generic_internal_errors() -> None:
    request = httpx2.Request("POST", "https://example.com/mcp")

    def reply(status: int, **headers: str) -> httpx2.Response:
        return httpx2.Response(status, request=request, headers=headers)

    async def overloaded() -> None:
        await record_http_failure(reply(200))
        await record_http_failure(reply(503, **{"Retry-After": "2"}))
        raise MCPError(types.INTERNAL_ERROR, "Server returned an error response")

    async def rejected() -> None:
        await record_http_failure(reply(401))
        raise MCPError(types.INTERNAL_ERROR, "Server returned an error response")

    async def broken() -> None:
        await record_http_failure(reply(200))
        raise MCPError(types.INTERNAL_ERROR, "oops")

    with pytest.raises(ServerUnavailableError) as raised:
        await translated(overloaded())
    assert raised.value.retry_after == 2.0
    with pytest.raises(AuthenticationError):
        await translated(rejected())
    with pytest.raises(ServerError):
        await translated(broken())
    await record_http_failure(reply(503))
