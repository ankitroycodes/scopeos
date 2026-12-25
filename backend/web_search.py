"""Web discovery: find GitHub repositories mentioned in web search results."""

from __future__ import annotations

import asyncio
import logging
import re
from dataclasses import dataclass
from typing import Iterable, Protocol
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)


class WebSearchError(RuntimeError):
    pass


@dataclass
class WebResult:
    title: str
    url: str
    snippet: str = ""


class WebSearchProvider(Protocol):
    name: str

    async def search(self, query: str, max_results: int = 8) -> list[WebResult]: ...


class TavilyProvider:
    """Tavily Search API provider (https://tavily.com)."""

    name = "tavily"

    def __init__(self, api_key: str, *, base_url: str = "https://api.tavily.com", timeout: float = 20.0, client: httpx.AsyncClient | None = None):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=timeout)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def search(self, query: str, max_results: int = 8) -> list[WebResult]:
        payload = {"query": query, "max_results": max_results, "search_depth": "basic", "include_answer": False}
        headers = {"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"}
        try:
            resp = await self._client.post(f"{self.base_url}/search", json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise WebSearchError(f"Web search request failed: {exc}") from exc
        if resp.status_code >= 400:
            raise WebSearchError(f"Web search returned {resp.status_code}: {resp.text[:200]}")
        data = resp.json()
        results: list[WebResult] = []
        for item in data.get("results") or []:
            url = str(item.get("url") or "")
            if not url:
                continue
            results.append(WebResult(title=str(item.get("title") or ""), url=url, snippet=str(item.get("content") or "")))
        return results[:max_results]


_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})$")
_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]+$")

_RESERVED_OWNERS = frozenset(
    {
        "about", "apps", "collections", "contact", "customer-stories", "dashboard", "docs", "enterprise",
        "events", "explore", "features", "github", "issues", "join", "login", "marketplace", "new",
        "notifications", "organizations", "orgs", "pricing", "pulls", "readme", "resources", "search",
        "security", "sessions", "settings", "signup", "site", "solutions", "sponsors", "stars", "team",
        "topics", "trending", "users", "watching", "codespaces", "mobile", "premium-support", "nonprofit",
    }
)

_NON_REPO_NAMES = frozenset({"issues", "pulls", "blob", "tree", "releases", "tags", "wiki", "actions", "graphs", "network", "stargazers", "discussions"})


def extract_github_repos(results: Iterable[WebResult]) -> list[str]:
    """Extract unique ``owner/repo`` slugs from search result URLs on github.com."""
    repos: list[str] = []
    seen: set[str] = set()
    for result in results:
        try:
            parts = urlsplit((result.url or "").strip())
        except ValueError:
            continue
        if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in ("github.com", "www.github.com"):
            continue
        segments = [segment for segment in parts.path.split("/") if segment]
        if len(segments) < 2:
            continue
        owner, name = segments[0], segments[1].removesuffix(".git")
        if not _OWNER_RE.fullmatch(owner) or not _REPO_NAME_RE.fullmatch(name):
            continue
        if owner.lower() in _RESERVED_OWNERS or name.lower() in _NON_REPO_NAMES:
            continue
        full_name = f"{owner}/{name}"
        key = full_name.lower()
        if key not in seen:
            seen.add(key)
            repos.append(full_name)
    return repos


async def discover_repos_from_web(provider: WebSearchProvider, web_queries: list[str], *, max_results: int = 8) -> list[str]:
    """Run all web queries concurrently and return unique GitHub repos found."""
    if not web_queries:
        return []
    responses = await asyncio.gather(
        *(provider.search(query, max_results=max_results) for query in web_queries),
        return_exceptions=True,
    )
    all_results: list[WebResult] = []
    for response in responses:
        if isinstance(response, Exception):
            logger.warning("Web search query failed: %s", response)
            continue
        all_results.extend(response)
    return extract_github_repos(all_results)
