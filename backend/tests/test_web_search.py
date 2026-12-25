import httpx

from backend.web_search import TavilyProvider, WebResult, discover_repos_from_web, extract_github_repos


def test_extract_github_repos_filters_reserved_and_dedupes():
    results = [
        WebResult(title="a", url="https://github.com/acme/demo"),
        WebResult(title="b", url="https://github.com/acme/demo/issues/1"),
        WebResult(title="c", url="https://www.github.com/acme/demo.git"),
        WebResult(title="d", url="https://github.com/acme/other/tree/main"),
        WebResult(title="e", url="https://github.com/topics/python"),
        WebResult(title="f", url="https://github.com/explore"),
        WebResult(title="g", url="https://example.com/https://github.com/not/a-real-match"),
        WebResult(title="h", url="https://github.com/ACME/Demo"),
        WebResult(title="i", url="https://github.com/acme/pulls"),
    ]
    repos = extract_github_repos(results)
    assert repos == ["acme/demo", "acme/other"]


class FakeProvider:
    name = "fake"

    def __init__(self, responses):
        self.responses = responses
        self.queries = []

    async def search(self, query, max_results=8):
        self.queries.append(query)
        response = self.responses[query]
        if isinstance(response, Exception):
            raise response
        return response


async def test_discover_repos_merges_queries_and_skips_failed_ones():
    provider = FakeProvider(
        {
            "q1": [WebResult("x", "https://github.com/a/one"), WebResult("y", "https://github.com/b/two")],
            "q2": RuntimeError("search backend down"),
            "q3": [WebResult("z", "https://github.com/b/two/blob/main/README.md"), WebResult("w", "https://github.com/c/three")],
        }
    )
    repos = await discover_repos_from_web(provider, ["q1", "q2", "q3"])
    assert repos == ["a/one", "b/two", "c/three"]
    assert provider.queries == ["q1", "q2", "q3"]


async def test_discover_repos_empty_queries_no_calls():
    provider = FakeProvider({})
    assert await discover_repos_from_web(provider, []) == []
    assert provider.queries == []


async def test_tavily_provider_parses_results_and_sends_auth():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        import json

        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "results": [
                    {"title": "A", "url": "https://github.com/acme/demo", "content": "great"},
                    {"title": "B", "url": "", "content": "skip me"},
                ]
            },
        )

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = TavilyProvider("tvly-secret", client=http)
    results = await provider.search("good first issue python", max_results=5)
    assert seen["url"] == "https://api.tavily.com/search"
    assert seen["auth"] == "Bearer tvly-secret"
    assert seen["body"]["query"] == "good first issue python"
    assert seen["body"]["max_results"] == 5
    assert results == [WebResult(title="A", url="https://github.com/acme/demo", snippet="great")]
    await http.aclose()


async def test_tavily_provider_raises_on_http_error():
    import pytest

    from backend.web_search import WebSearchError

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, text="unauthorized")

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = TavilyProvider("bad", client=http)
    with pytest.raises(WebSearchError):
        await provider.search("q")
    await http.aclose()
