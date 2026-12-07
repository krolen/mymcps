"""
Crawl4AI Crawler MCP Server

A FastMCP 3+ based MCP server that provides web crawling and content extraction
functionality using the crawl4ai library.
"""

import asyncio
import os
from contextlib import asynccontextmanager
from http import HTTPStatus

from bs4 import BeautifulSoup, SoupStrainer
from crawl4ai.docker_client import Crawl4aiDockerClient
from fastmcp import FastMCP, Context

from tools.common.health_logger import health_logger
from tools.crawler.constants import CRAWL4AI_SERVER_URL, CRAWL_HTTP_TIMEOUT_SECONDS
from tools.crawler.crawl4ai.client import Crawl4AIClient
from tools.crawler.crawl4ai.cleanup import run_cleanup_loop
from tools.crawler.models import CrawlResult, CrawlResponse


# Result utility functions
def is_success(result) -> bool:
    """Check if a crawl result indicates success."""
    return getattr(result, 'success', False)


def get_error(result, default: str = "Unknown error") -> str:
    """Extract error message from a crawl result."""
    return getattr(result, 'error', None) or getattr(result, 'error_message', None) or default


def get_markdown_content(result, *, prune_markdown: bool = True) -> str:
    """Select the requested Markdown variant from the crawl result."""
    markdown = getattr(result, 'markdown', 'No markdown content available')
    field = 'fit_markdown' if prune_markdown else 'raw_markdown'
    return getattr(markdown, field, markdown)


def get_html_content(result) -> str:
    """Extract HTML content from a crawl result."""
    return getattr(result, 'html', 'No HTML content available')


def is_missing_page(html: str) -> bool:
    """Recognize an explicit missing-page template before Markdown pruning."""
    page = BeautifulSoup(html, "html.parser", parse_only=SoupStrainer(["title", "h1"]))
    if page.title is None:
        return False

    title = " ".join(page.title.get_text(" ", strip=True).lower().split())
    if not title.startswith("page not found"):
        return False

    return any(
        " ".join(heading.get_text(" ", strip=True).lower().split()) == "page not found"
        for heading in page.find_all("h1")
    )


def build_crawl_result(
    url: str, result, extract_markdown: bool = True, *, prune_markdown: bool = True,
) -> CrawlResult:
    status_code = getattr(result, "redirected_status_code", None)
    if status_code is None:
        status_code = getattr(result, "status_code", None)
    final_url = getattr(result, "redirected_url", None)

    error = None
    if status_code is not None and 400 <= status_code < 600:
        error = f"HTTP {status_code}"
        try:
            error += f" {HTTPStatus(status_code).phrase}"
        except ValueError:
            # Sites can return nonstandard HTTP error codes.
            pass
    elif not is_success(result):
        error = get_error(result)
    elif is_missing_page(get_html_content(result) or ""):
        error = "Page not found (detected from the page title and heading)"

    if error is not None:
        health_logger.log_event("crawl", url, "error", error)
        return CrawlResult(
            url=url, content="", success=False, error=error,
            status_code=status_code, final_url=final_url,
        )

    health_logger.log_event("crawl", url, "success")
    content = (
        get_markdown_content(result, prune_markdown=prune_markdown)
        if extract_markdown else get_html_content(result)
    )
    return CrawlResult(
        url=url, content=content, success=True,
        status_code=status_code, final_url=final_url,
    )


@asynccontextmanager
async def lifespan(app: FastMCP):
    print("LIFESPAN STARTING")
    api_token = os.getenv("CRAWL4AI_API_TOKEN")
    if not api_token:
        raise RuntimeError("CRAWL4AI_API_TOKEN must be set to connect to Crawl4AI")
    async with Crawl4aiDockerClient(base_url=CRAWL4AI_SERVER_URL, timeout=CRAWL_HTTP_TIMEOUT_SECONDS) as client:
        print("CLIENT READY:", client)
        crawler = Crawl4AIClient(client, api_token=api_token)
        
        # Keep local cleanup as a fallback when the remote janitor misses browsers.
        bg_task = asyncio.create_task(run_cleanup_loop(crawler))
        try:
            yield {"crawler": crawler}
        finally:
            # Stop background task on shutdown, ensuring it happens even on error
            bg_task.cancel()
            try:
                await bg_task
            except asyncio.CancelledError:
                pass
            
    print("LIFESPAN SHUTDOWN")


mcp = FastMCP(name="crawl4ai-crawler", lifespan=lifespan)


@mcp.tool(
    name="web_crawl_url"
)
async def crawl_url(
    ctx: Context,
    url: str,
    extract_markdown: bool = True,
    session_id: str | None = None,
    prune_markdown: bool = True,
) -> CrawlResult:
    """
    Crawl a specific URL and extract its content using stealth configurations.
    Use this tool when you already have a target URL and need its markdown or HTML content for analysis.
    HTTP errors and detected missing pages return success=false.

    Use pruned Markdown for summaries of articles and other prose. Set
    prune_markdown=false when the task needs exact values, tables, lists, labels,
    or complete coverage. If unsure, start with raw Markdown. If a pruned result
    omits requested information, retry with prune_markdown=false before concluding
    the page lacks it.

    Args:
        url: The URL to crawl.
        extract_markdown: Whether to return the content as markdown. Defaults to True.
        session_id: retained for API compatibility; remote Crawl4AI requests do not support session reuse.
        prune_markdown: Return pruned Markdown by default. Set to False for raw Markdown,
            which can retain structured data omitted by pruning. Applies only to Markdown output.
    """
    print("CTX ATTRS:", dir(ctx))
    print("LIFESPAN:", getattr(ctx, 'lifespan_context', 'NOT FOUND'))
    print("STATE:", getattr(ctx, 'state', 'NOT FOUND'))

    client = ctx.lifespan_context["crawler"]
    result = await client.crawl_single_url(url, session_id=session_id)
    return build_crawl_result(url, result, extract_markdown, prune_markdown=prune_markdown)


@mcp.tool(
    name="web_crawl_multiple_urls"
)
async def crawl_multiple_urls(
    ctx: Context, urls: list[str], session_id: str = None, prune_markdown: bool = True,
) -> CrawlResponse:
    """
    Crawl multiple URLs in parallel (respecting the global concurrency limit).
    HTTP errors and detected missing pages return success=false for the affected URL.

    Use pruned Markdown for summaries of articles and other prose. Set
    prune_markdown=false when the task needs exact values, tables, lists, labels,
    or complete coverage. If unsure, start with raw Markdown. If a pruned result
    omits requested information, retry the affected URLs with prune_markdown=false
    before concluding the pages lack it.

    Args:
        ctx: The MCP context.
        urls: A list of URLs to crawl.
        session_id: retained for API compatibility; remote Crawl4AI requests do not support session reuse.
        prune_markdown: Return pruned Markdown by default. Set to False for raw Markdown,
            which can retain structured data omitted by pruning.
    """
    crawler = ctx.lifespan_context["crawler"]

    # Limit fan-out independently of the client-wide concurrency cap.
    request_semaphore = asyncio.Semaphore(5)

    async def crawl_with_limit(url: str):
        async with request_semaphore:
            result = await crawler.crawl_single_url(url)
            return url, result

    # Process all URLs with bounded concurrency.
    tasks = [crawl_with_limit(url) for url in urls]
    all_results = await asyncio.gather(*tasks)

    return CrawlResponse(results=[
        build_crawl_result(url, result, prune_markdown=prune_markdown)
        for url, result in all_results
    ])


# Removed redundant deep_merge as it is now part of Crawl4AIClient._deep_merge


if __name__ == "__main__":
    async def run_test():
        test_url = "https://www.google.com/search?q=toronto+news&tbs=qdr:d"
        print(f"Testing crawl_url tool: {test_url}")

        try:
            async with Crawl4aiDockerClient(base_url=CRAWL4AI_SERVER_URL, timeout=CRAWL_HTTP_TIMEOUT_SECONDS) as client:
                crawler = Crawl4AIClient(client, api_token=os.environ["CRAWL4AI_API_TOKEN"])
                result = await crawler.crawl_single_url(test_url, session_id="aaaa")

                if is_success(result):
                    print("SUCCESS!")
                    print("\n--- Full Response ---\n")
                    if hasattr(result, 'markdown') and hasattr(result.markdown, 'fit_markdown'):
                        print(result.markdown.fit_markdown)
                    else:
                        print(get_markdown_content(result))
                    print("\n--- End of Response ---")
                else:
                    print(f"FAILED: {get_error(result)}")
        except Exception as e:
            print(f"Unexpected Error: {e}")


    asyncio.run(run_test())
