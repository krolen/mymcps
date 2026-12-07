from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastmcp import Client

from tools.crawler.crawl4ai import server


@pytest.mark.asyncio
async def test_crawl_tools_report_http_errors_and_missing_pages(monkeypatch):
    http_error_url = "https://example.com/redirect"
    missing_url = "https://example.com/wrong-path"
    working_url = "https://example.com/config"
    pages = {
        http_error_url: SimpleNamespace(
            success=True, status_code=302, redirected_status_code=404, redirected_url=missing_url,
        ),
        missing_url: SimpleNamespace(
            success=True,
            status_code=200,
            html="<title>Page Not Found | npm Docs</title><h1>Page <span>Not Found</span></h1>",
            markdown=SimpleNamespace(fit_markdown="Navigation links"),
        ),
        working_url: SimpleNamespace(
            success=True,
            status_code=200,
            html="<title>Config</title><h1>Config</h1><p>Page not found troubleshooting</p>",
            markdown=SimpleNamespace(
                fit_markdown="Configuration reference",
                raw_markdown="Configuration reference\nRetries: 3\nTimeout: 5s",
            ),
        ),
    }
    crawler = SimpleNamespace(crawl_single_url=AsyncMock(side_effect=lambda url, **_: pages[url]))
    monkeypatch.setenv("CRAWL4AI_API_TOKEN", "test")
    monkeypatch.setattr(server, "Crawl4aiDockerClient", MagicMock())
    monkeypatch.setattr(server, "Crawl4AIClient", lambda *args, **kwargs: crawler)
    monkeypatch.setattr(server, "run_cleanup_loop", AsyncMock())
    monkeypatch.setattr(server.health_logger, "log_event", MagicMock())

    async with Client(server.mcp) as client:
        tools = {tool.name: tool for tool in await client.list_tools()}
        assert "web_crawl_multiple_urls" in tools
        properties = tools["web_crawl_url"].output_schema["properties"]
        assert properties["status_code"]["description"]
        assert properties["final_url"]["description"]
        single = await client.call_tool("web_crawl_url", {"url": http_error_url})
        batch = await client.call_tool(
            "web_crawl_multiple_urls", {"urls": [working_url, missing_url, http_error_url]},
        )
        raw = await client.call_tool(
            "web_crawl_url", {"url": working_url, "prune_markdown": False},
        )
        raw_batch = await client.call_tool(
            "web_crawl_multiple_urls", {"urls": [working_url, missing_url], "prune_markdown": False},
        )
        html = await client.call_tool(
            "web_crawl_url", {"url": working_url, "prune_markdown": False, "extract_markdown": False},
        )

    working, missing, http_error = batch.structured_content["results"]
    assert single.structured_content == http_error
    assert http_error == {
        "url": http_error_url,
        "final_url": missing_url,
        "status_code": 404,
        "success": False,
        "error": "HTTP 404 Not Found",
        "content": "",
    }
    assert missing["url"] == missing_url
    assert missing["status_code"] == 200
    assert missing["success"] is False
    assert missing["error"].startswith("Page not found")
    assert missing["content"] == ""
    assert working["success"] is True
    assert working["content"] == "Configuration reference"
    assert raw.structured_content == {
        **working, "content": "Configuration reference\nRetries: 3\nTimeout: 5s",
    }
    assert raw_batch.structured_content["results"] == [raw.structured_content, missing]
    assert html.structured_content == {**working, "content": pages[working_url].html}
