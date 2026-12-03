"""Проверки discovery и HTTP-контракта validate_robots через MCP."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import httpx
import pytest
import respx
from fastmcp import Client

from atomno_mcp_seo_audit import server
from atomno_mcp_seo_audit.client import DetailWebClient
from atomno_mcp_seo_audit.config import Settings

BASE = "https://robots.test"
CONTENT = "User-agent: *\nDisallow: /catalog"
LEGACY_RESPONSE = {"valid": True, "issues": [], "rules_count": 1, "user_agents": ["*"]}


@pytest.fixture
async def tool_client(monkeypatch):
    settings = Settings(api_base=BASE, api_key="fixture-key", timeout=5.0, lang="ru")
    backend = DetailWebClient(settings)
    monkeypatch.setattr(server, "_client", backend)
    try:
        async with Client(server.mcp) as client:
            yield client
    finally:
        await backend.aclose()


@respx.mock
async def test_validate_robots_optional_path_and_legacy_payload(tool_client):
    path = "https://example.test/catalog/items?x=1#anchor"
    extension = {"backend_extension": {"example": ["fixture"]}}
    route = respx.post(f"{BASE}/tools/robots").mock(
        side_effect=[
            httpx.Response(200, json=LEGACY_RESPONSE),
            httpx.Response(200, json={**LEGACY_RESPONSE, **extension}),
        ]
    )
    tools = await tool_client.list_tools()
    schema = next(tool.inputSchema for tool in tools if tool.name == "validate_robots")
    assert schema["required"] == ["content"]
    assert "/catalog/item" in schema["properties"]["path"]["description"]
    assert route.call_count == 0

    old = await tool_client.call_tool("validate_robots", {"content": CONTENT})
    assert old.structured_content == {
        **LEGACY_RESPONSE,
        "summary_text": "robots.txt: валиден ✅\n1 user-agent · 1 правил · 0 sitemap",
    }
    new = await tool_client.call_tool(
        "validate_robots", {"content": CONTENT, "lang": "en", "path": path}
    )
    assert new.structured_content["backend_extension"] == extension["backend_extension"]
    requests = [call.request for call in route.calls]
    assert [json.loads(request.content) for request in requests] == [
        {"content": CONTENT, "lang": "ru"},
        {"content": CONTENT, "lang": "en", "path": path},
    ]
    assert [request.headers["Authorization"] for request in requests] == ["Bearer fixture-key"] * 2


@respx.mock
async def test_validate_robots_redacts_rejected_path(tool_client, caplog, capsys):
    marker = "fixture-query-marker"
    invalid_path = f"ftp://example.test/catalog?q={marker}"
    route = respx.post(f"{BASE}/tools/robots").mock(
        return_value=httpx.Response(422, json={"detail": [{"loc": ["body", "path"], "input": invalid_path}]})
    )
    too_long = await tool_client.call_tool(
        "validate_robots", {"content": CONTENT, "path": f"/{marker}" + "x" * 8192}
    )
    assert too_long.structured_content == {
        "error": "backend 422: robots.txt page path must be at most 8192 characters"
    }
    assert route.call_count == 0

    rejected = await tool_client.call_tool(
        "validate_robots", {"content": CONTENT, "path": invalid_path}
    )
    assert rejected.structured_content == {
        "error": "backend 422: robots.txt validation rejected the request. Check content, lang and path."
    }
    assert route.call_count == 1
    assert json.loads(route.calls.last.request.content)["path"] == invalid_path
    assert marker not in caplog.text
    captured = capsys.readouterr()
    assert marker not in captured.err
    assert marker not in captured.out


@pytest.mark.parametrize(
    ("response", "error"),
    [
        (httpx.ReadTimeout("fixture timeout"), "timeout calling /tools/robots"),
        (httpx.Response(200, text="unparseable", headers={"Content-Type": "application/json"}),
         "invalid JSON in response"),
    ],
)
@respx.mock
async def test_validate_robots_path_reports_unavailable_or_invalid_response(tool_client, response, error):
    respx.post(f"{BASE}/tools/robots").mock(side_effect=[response])
    result = await tool_client.call_tool(
        "validate_robots", {"content": CONTENT, "path": "/catalog/item"}
    )
    assert error in result.structured_content["error"]
    assert "summary_text" not in result.structured_content


@respx.mock
async def test_validate_robots_without_path_keeps_existing_validation_detail(tool_client):
    route = respx.post(f"{BASE}/tools/robots").mock(
        return_value=httpx.Response(422, json={"detail": "robots.txt is required"})
    )
    result = await tool_client.call_tool("validate_robots", {"content": ""})
    assert result.structured_content == {"error": "backend 422: robots.txt is required"}
    assert json.loads(route.calls.last.request.content) == {"content": "", "lang": "ru"}


@pytest.mark.parametrize(
    ("response", "expected_detail"),
    [
        (httpx.Response(503, text="gateway temporarily unavailable"), "gateway temporarily unavailable"),
        (httpx.Response(503, json={"message": "service restarting"}), "service restarting"),
        (httpx.Response(503, json={"state": "maintenance"}), "{'state': 'maintenance'}"),
    ],
)
@respx.mock
async def test_validate_robots_without_path_keeps_legacy_provider_error(tool_client, response, expected_detail):
    route = respx.post(f"{BASE}/tools/robots").mock(return_value=response)
    result = await tool_client.call_tool("validate_robots", {"content": CONTENT})
    assert result.structured_content == {"error": f"backend 503: {expected_detail}"}
    assert json.loads(route.calls.last.request.content) == {"content": CONTENT, "lang": "ru"}


@respx.mock
def test_validate_robots_opens_backend_client_lazily_and_reuses_it(monkeypatch):
    settings = Settings(api_base=BASE, api_key="fixture-key", timeout=5.0, lang="ru")
    exit_callbacks = []
    monkeypatch.setattr(server, "_client", None)
    monkeypatch.setattr(server, "_settings", settings)
    monkeypatch.setattr(server, "atexit", SimpleNamespace(register=exit_callbacks.append))
    route = respx.post(f"{BASE}/tools/robots").mock(
        return_value=httpx.Response(200, json=LEGACY_RESPONSE)
    )

    async def call_twice():
        async with Client(server.mcp) as client:
            await client.list_tools()
            assert server._client is None
            assert route.call_count == 0
            old = await client.call_tool("validate_robots", {"content": CONTENT})
            backend = server._client
            assert backend is not None
            new = await client.call_tool(
                "validate_robots", {"content": CONTENT, "path": "/catalog/item"}
            )
            assert server._client is backend
            assert old.structured_content == new.structured_content
            return backend

    try:
        backend = asyncio.run(call_twice())
        assert len(exit_callbacks) == 1
        assert route.call_count == 2
        assert not backend._client.is_closed
    finally:
        for close in exit_callbacks:
            close()
    assert backend._client.is_closed
