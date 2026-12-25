import base64
import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from backend.github_client import (
    GitHubClient,
    GitHubError,
    GitHubNotFound,
    GitHubRateLimitError,
    linked_open_prs_from_timeline,
)
from backend.tests.test_filters import make_issue


def make_client(handler, **kwargs):
    transport = httpx.MockTransport(handler)
    http = httpx.AsyncClient(transport=transport)
    return GitHubClient("test-token", client=http, **kwargs)


def raw_issue(number=1, repo="acme/demo", **overrides):
    data = {
        "number": number,
        "title": f"Issue {number}",
        "html_url": f"https://github.com/{repo}/issues/{number}",
        "repository_url": f"https://api.github.com/repos/{repo}",
        "labels": [{"name": "good first issue"}],
        "body": "Body text",
        "user": {"login": "alice"},
        "assignees": [],
        "comments": 2,
        "created_at": "2026-12-01T00:00:00Z",
        "updated_at": "2026-12-02T00:00:00Z",
        "state": "open",
    }
    data.update(overrides)
    return data


async def test_search_issues_maps_and_skips_pull_requests():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/search/issues"
        assert request.url.params["q"] == "is:issue is:open"
        assert request.headers["authorization"] == "Bearer test-token"
        return httpx.Response(
            200,
            json={"items": [raw_issue(1), {"number": 2, "title": "PR", "pull_request": {"url": "x"}}, raw_issue(3, labels=["bug"], assignees=[{"login": "bob"}])]},
        )

    client = make_client(handler)
    issues = await client.search_issues("is:issue is:open")
    assert [i.number for i in issues] == [1, 3]
    first, third = issues
    assert first.repo_full_name == "acme/demo"
    assert first.labels == ["good first issue"]
    assert first.author == "alice"
    assert first.assignees == []
    assert first.created_at == datetime(2026, 12, 1, tzinfo=timezone.utc)
    assert third.labels == ["bug"]
    assert third.assignees == ["bob"] and third.is_assigned


async def test_search_issues_normalizes_query_and_logs_zero_total_count(caplog, capsys):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["q"] = request.url.params["q"]
        return httpx.Response(200, json={"total_count": 0, "items": []})

    caplog.set_level(logging.INFO, logger="backend.github_client")
    client = make_client(handler)
    issues = await client.search_issues("is:issue is:open label:good first issue pushed:>2026-11-24")
    assert issues == []
    assert seen["q"] == 'is:issue is:open label:"good first issue" updated:>2026-11-24'
    records = [record for record in caplog.records if record.name == "backend.github_client"]
    assert any(
        "issue search status=200 total_count=0 returned=0" in record.getMessage()
        and seen["q"] in record.getMessage()
        for record in records
    )
    assert any(record.levelno == logging.WARNING for record in records)
    out = capsys.readouterr().out
    assert "[GitHub] issue search status=200 total_count=0 returned=0" in out
    assert seen["q"] in out


async def test_search_issues_logs_nonzero_total_count_and_repository_search(caplog):
    def issues_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"total_count": 42, "items": [raw_issue(1)]})

    def repos_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"total_count": 7, "items": [{"full_name": "acme/small"}]})

    caplog.set_level(logging.INFO, logger="backend.github_client")
    issues = await make_client(issues_handler).search_issues('is:issue label:"help wanted"')
    assert [i.number for i in issues] == [1]
    repos = await make_client(repos_handler).search_repositories("language:Python")
    assert [r.full_name for r in repos] == ["acme/small"]
    messages = [record.getMessage() for record in caplog.records]
    assert any("issue search status=200 total_count=42 returned=1" in m for m in messages)
    assert any("repository search status=200 total_count=7 returned=1" in m for m in messages)


async def test_search_validation_errors_return_empty_quietly(caplog, capsys):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"message": "Validation Failed"})

    caplog.set_level(logging.INFO, logger="backend.github_client")
    client = make_client(handler)
    assert await client.search_issues("is:issue is:open label:good first issue") == []
    assert await client.search_repositories("language:Python pushed:>bad") == []
    records = [record for record in caplog.records if record.name == "backend.github_client"]
    messages = [record.getMessage() for record in records]
    assert any("issue search status=422 total_count=n/a" in m for m in messages)
    assert any("repository search status=422 total_count=n/a" in m for m in messages)
    assert all(record.levelno < logging.WARNING for record in records)
    assert capsys.readouterr().out == ""


async def test_search_server_error_still_raises_and_warns(caplog):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(400, json={"message": "Bad Request"})

    caplog.set_level(logging.INFO, logger="backend.github_client")
    client = make_client(handler)
    with pytest.raises(GitHubError) as excinfo:
        await client.search_issues("is:issue is:open label:good first issue")
    assert excinfo.value.status_code == 400
    records = [record for record in caplog.records if record.name == "backend.github_client"]
    assert any(
        record.levelno == logging.WARNING and "issue search status=400" in record.getMessage()
        for record in records
    )


async def test_search_issues_truncates_long_body():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": [raw_issue(1, body="x" * 100)]})

    client = make_client(handler)
    from backend.github_client import map_issue

    issue = map_issue(raw_issue(1, body="x" * 100), body_limit=50)
    assert issue.body.endswith("…[truncated]")
    assert len(issue.body) < 100


async def test_primary_rate_limit_raises_with_reset_time():
    reset = int((datetime.now(timezone.utc) + timedelta(hours=1)).timestamp())

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            403,
            headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)},
            json={"message": "API rate limit exceeded"},
        )

    client = make_client(handler)
    with pytest.raises(GitHubRateLimitError) as excinfo:
        await client.get_repo("acme/demo")
    assert excinfo.value.reset_at is not None
    assert "rate limit" in str(excinfo.value).lower()


async def test_short_secondary_rate_limit_waits_and_retries(monkeypatch):
    calls = {"n": 0}
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("backend.github_client.asyncio.sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(429, headers={"retry-after": "2"}, json={"message": "secondary rate limit"})
        return httpx.Response(200, json={"full_name": "acme/demo", "stargazers_count": 5})

    client = make_client(handler)
    repo = await client.get_repo("acme/demo")
    assert repo.full_name == "acme/demo" and repo.stars == 5
    assert slept == [2.0]


async def test_server_error_is_retried_then_succeeds(monkeypatch):
    calls = {"n": 0}
    slept = []

    async def fake_sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr("backend.github_client.asyncio.sleep", fake_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(502, text="bad gateway")
        return httpx.Response(200, json={"full_name": "acme/demo"})

    client = make_client(handler, max_attempts=3)
    repo = await client.get_repo("acme/demo")
    assert repo.full_name == "acme/demo"
    assert len(slept) == 2


async def test_404_maps_to_not_found_and_get_json_returns_none():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404, json={"message": "Not Found"})

    client = make_client(handler)
    assert await client.get_repo("acme/missing") is None
    with pytest.raises(GitHubNotFound):
        await client._request("GET", "/repos/acme/missing")


async def test_non_rate_limit_403_is_plain_error():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403, json={"message": "Resource not accessible"})

    client = make_client(handler)
    with pytest.raises(GitHubError) as excinfo:
        await client.get_repo("acme/demo")
    assert not isinstance(excinfo.value, GitHubRateLimitError)


async def test_get_repo_maps_metadata():
    raw = {
        "full_name": "acme/demo",
        "html_url": "https://github.com/acme/demo",
        "description": "Demo",
        "stargazers_count": 42,
        "forks_count": 3,
        "open_issues_count": 7,
        "language": "Python",
        "topics": ["cli"],
        "pushed_at": "2026-12-20T00:00:00Z",
        "license": {"spdx_id": "MIT"},
        "default_branch": "main",
        "archived": False,
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=raw)

    client = make_client(handler)
    repo = await client.get_repo("acme/demo")
    assert repo.stars == 42 and repo.language == "Python" and repo.license == "MIT"
    assert repo.pushed_at == datetime(2026, 12, 20, tzinfo=timezone.utc)


def test_linked_open_prs_from_timeline_only_open_cross_references():
    events = [
        {"event": "labeled"},
        {"event": "cross-referenced", "source": {"issue": {"number": 10, "state": "open", "pull_request": {"url": "x"}, "title": "Fix it", "html_url": "u10"}}},
        {"event": "cross-referenced", "source": {"issue": {"number": 11, "state": "closed", "pull_request": {"url": "x"}}}},
        {"event": "cross-referenced", "source": {"issue": {"number": 12, "state": "open", "title": "Plain issue"}}},
        {"event": "cross-referenced", "source": {"issue": {"number": 10, "state": "open", "pull_request": {"url": "x"}}}},
        {"event": "cross-referenced", "source": {"issue": {"number": 13, "state": "open", "pull_request": {"url": "x"}, "title": "Other", "html_url": "u13"}}},
    ]
    linked = linked_open_prs_from_timeline(events)
    assert [pr["number"] for pr in linked] == [10, 13]
    assert linked[0]["url"] == "u10"


async def test_get_user_repos_paginates_until_short_page():
    pages_requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params.get("page", "1"))
        pages_requested.append(page)
        count = 100 if page == 1 else 7
        return httpx.Response(200, json=[{"name": f"r{page}-{i}"} for i in range(count)])

    client = make_client(handler)
    repos = await client.get_user_repos("dev", max_pages=3)
    assert len(repos) == 107
    assert pages_requested == [1, 2]


async def test_find_contributing_in_root_and_github_dir():
    root = [{"name": "README.md", "type": "file", "path": "README.md"}, {"name": ".github", "type": "dir", "path": ".github"}]
    github_dir = [{"name": "CONTRIBUTING.md", "type": "file", "path": ".github/CONTRIBUTING.md"}]

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/demo/contents":
            return httpx.Response(200, json=root)
        if path == "/repos/acme/demo/contents/.github":
            return httpx.Response(200, json=github_dir)
        return httpx.Response(404, json={"message": "Not Found"})

    client = make_client(handler)
    assert await client.find_contributing("acme/demo") == ".github/CONTRIBUTING.md"


async def test_find_contributing_returns_none_when_missing():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/acme/demo/contents":
            return httpx.Response(200, json=[{"name": "README.md", "type": "file", "path": "README.md"}])
        return httpx.Response(404, json={"message": "Not Found"})

    client = make_client(handler)
    assert await client.find_contributing("acme/demo") is None


async def test_get_readme_and_file_text_raw():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/acme/demo/readme":
            return httpx.Response(200, text="# Demo\n## Install\nnpm install")
        if request.url.path == "/repos/acme/demo/contents/CONTRIBUTING.md":
            return httpx.Response(200, text="Please run tests.")
        return httpx.Response(404)

    client = make_client(handler)
    assert "npm install" in await client.get_readme("acme/demo")
    assert await client.get_file_text("acme/demo", "CONTRIBUTING.md") == "Please run tests."
    assert await client.get_readme("acme/missing") is None


async def test_get_readme_falls_back_to_base64_json():
    content = base64.b64encode(b"# Demo\n## Setup\npip install demo").decode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"content": content})

    client = make_client(handler)
    assert "pip install demo" in await client.get_readme("acme/demo")


async def test_get_repo_docs_runs_both_calls():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/repos/acme/demo/contents":
            return httpx.Response(200, json=[{"name": "CONTRIBUTING.md", "type": "file", "path": "CONTRIBUTING.md"}])
        if request.url.path.endswith("/readme"):
            return httpx.Response(200, text="# Demo")
        return httpx.Response(404)

    client = make_client(handler)
    docs = await client.get_repo_docs("acme/demo")
    assert docs.contributing_path == "CONTRIBUTING.md"
    assert docs.readme_text == "# Demo"


async def test_collect_recent_issue_comments_skips_zero_comment_issues():
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/repos/acme/demo/issues":
            return httpx.Response(
                200,
                json=[
                    {"number": 1, "comments": 2},
                    {"number": 2, "comments": 0},
                    {"number": 3, "comments": 1},
                    {"number": 9, "comments": 0, "pull_request": {"url": "x"}},
                ],
            )
        if "/comments" in path:
            requested.append(path)
            return httpx.Response(200, json=[{"body": "hi", "author_association": "OWNER", "created_at": "2026-12-20T00:00:00Z", "user": {"login": "m", "type": "User"}}])
        return httpx.Response(404)

    client = make_client(handler)
    comments = await client.collect_recent_issue_comments("acme/demo", sample_size=5)
    assert len(comments) == 3
    assert len(comments[0]) == 1 and len(comments[1]) == 0
    assert len(requested) == 2
    assert not any(path.endswith("/issues/9/comments") for path in requested)


async def test_get_repo_tree_filters_noise_and_sorts_by_depth():
    tree = {
        "tree": [
            {"path": "node_modules/pkg/index.js", "type": "blob"},
            {"path": "src/deep/nested/module.py", "type": "blob"},
            {"path": "src", "type": "tree"},
            {"path": "README.md", "type": "blob"},
            {"path": "src/main.py", "type": "blob"},
            {"path": ".github/workflows/ci.yml", "type": "blob"},
        ]
    }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/acme/demo/git/trees/main"
        assert request.url.params["recursive"] == "1"
        return httpx.Response(200, json=tree)

    client = make_client(handler)
    paths = await client.get_repo_tree("acme/demo", "main", max_entries=10)
    assert paths == ["README.md", "src/main.py", ".github/workflows/ci.yml", "src/deep/nested/module.py"]


async def test_get_issue_timeline_and_comments_return_empty_on_404():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    client = make_client(handler)
    assert await client.get_issue_timeline("acme/demo", 1) == []
    assert await client.get_issue_comments("acme/demo", 1) == []
    assert await client.get_repo_tree("acme/demo", "main") == []


# ---------------------------------------------------------------------------
# Repo-first discovery + repo health / acceptance odds
# ---------------------------------------------------------------------------


async def test_search_repositories_maps_results_and_sends_qualifiers():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/search/repositories"
        assert request.url.params["q"] == "language:Python archived:false pushed:>2026-11-24 stars:50..5000"
        assert request.url.params["per_page"] == "25"
        assert request.url.params["sort"] == "updated"
        assert request.url.params["order"] == "desc"
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "full_name": "acme/small",
                        "html_url": "https://github.com/acme/small",
                        "description": "Small CLI",
                        "stargazers_count": 420,
                        "forks_count": 12,
                        "open_issues_count": 9,
                        "language": "Python",
                        "topics": ["cli", "python"],
                        "pushed_at": "2026-12-20T00:00:00Z",
                        "license": {"spdx_id": "MIT"},
                        "default_branch": "main",
                        "archived": False,
                    },
                    {"full_name": ""},  # invalid item is skipped
                ]
            },
        )

    client = make_client(handler)
    repos = await client.search_repositories(
        "language:Python archived:false pushed:>2026-11-24 stars:50..5000", per_page=25
    )
    assert [r.full_name for r in repos] == ["acme/small"]
    repo = repos[0]
    assert repo.stars == 420 and repo.language == "Python" and repo.license == "MIT"
    assert repo.topics == ["cli", "python"]
    assert repo.pushed_at == datetime(2026, 12, 20, tzinfo=timezone.utc)


async def test_search_repositories_empty_and_404_return_empty_list():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"items": []})

    client = make_client(handler)
    assert await client.search_repositories("language:Go") == []

    def handler_404(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    client = make_client(handler_404)
    assert await client.search_repositories("language:Go") == []


async def test_get_recent_closed_pulls_maps_dates_author_association_and_bot_flag():
    def raw(number, *, merged=True, association="CONTRIBUTOR", user_type="User"):
        return {
            "number": number,
            "created_at": "2026-12-20T00:00:00Z",
            "closed_at": "2026-12-20T06:00:00Z",
            "merged_at": "2026-12-20T06:00:00Z" if merged else None,
            "user": {"login": f"user{number}", "type": user_type},
            "author_association": association,
        }

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/acme/demo/pulls"
        assert request.url.params["state"] == "closed"
        assert request.url.params["sort"] == "updated"
        assert request.url.params["direction"] == "desc"
        assert request.url.params["per_page"] == "10"
        return httpx.Response(200, json=[raw(1), raw(2, merged=False, association="OWNER"), raw(3, user_type="Bot")])

    client = make_client(handler)
    pulls = await client.get_recent_closed_pulls("acme/demo", limit=10)
    assert [p.number for p in pulls] == [1, 2, 3]
    first, second, third = pulls
    assert first.author == "user1" and first.author_association == "CONTRIBUTOR" and not first.is_bot
    assert first.created_at == datetime(2026, 12, 20, tzinfo=timezone.utc)
    assert first.merged_at == datetime(2026, 12, 20, 6, tzinfo=timezone.utc)
    assert first.closed_at == first.merged_at
    assert second.merged_at is None and second.closed_at is not None
    assert third.is_bot


async def test_count_open_pulls_paginates_only_up_to_cap():
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/acme/demo/pulls"
        assert request.url.params["state"] == "open"
        page = int(request.url.params["page"])
        per_page = int(request.url.params["per_page"])
        requested.append((page, per_page))
        return httpx.Response(200, json=[{"number": i} for i in range(per_page)])

    client = make_client(handler)
    assert await client.count_open_pulls("acme/demo", cap=150) == 150
    assert requested == [(1, 100), (2, 50)]

    requested.clear()
    client = make_client(lambda request: httpx.Response(200, json=[{"number": 1}, {"number": 2}]))
    assert await client.count_open_pulls("acme/demo", cap=100) == 2

    calls = {"n": 0}

    def fail_if_called(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        return httpx.Response(200, json=[])

    assert await make_client(fail_if_called).count_open_pulls("acme/demo", cap=0) == 0
    assert calls["n"] == 0


async def test_count_recent_commits_sends_since_and_respects_cap():
    since = datetime(2026, 11, 24, 12, 0, tzinfo=timezone.utc)
    requested = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/acme/demo/commits"
        requested.append(dict(request.url.params))
        n = int(request.url.params["per_page"])
        return httpx.Response(200, json=[{"sha": str(i)} for i in range(n)])

    client = make_client(handler)
    assert await client.count_recent_commits("acme/demo", since=since, cap=100) == 100
    assert requested[0]["since"].startswith("2026-11-24T12:00:00")
    assert requested[0]["per_page"] == "100"

    def short_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[{"sha": "a"}, {"sha": "b"}, {"sha": "c"}])

    assert await make_client(short_handler).count_recent_commits("acme/demo", since=since, cap=100) == 3
    assert await make_client(short_handler).count_recent_commits("acme/demo", since=since, cap=0) == 0


async def test_count_recent_commits_handles_empty_repo_409_as_zero():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"message": "Git Repository is empty."})

    client = make_client(handler)
    since = datetime(2026, 11, 24, tzinfo=timezone.utc)
    assert await client.count_recent_commits("acme/empty", since=since) == 0


async def test_get_open_beginner_issues_filters_prs_dedupes_and_limits_body():
    label_pages = {
        "good first issue": [
            raw_issue(1, labels=["good first issue"], body="x" * 80),
            raw_issue(2, labels=["good first issue", "help wanted"]),
            raw_issue(9, labels=["good first issue"], pull_request={"url": "x"}),
        ],
        "help wanted": [raw_issue(2, labels=["good first issue", "help wanted"]), raw_issue(3, labels=["help wanted"])],
    }
    seen_labels = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/repos/acme/demo/issues"
        assert request.url.params["state"] == "open"
        label = request.url.params["labels"]
        seen_labels.append(label)
        return httpx.Response(200, json=label_pages[label])

    client = make_client(handler)
    issues = await client.get_open_beginner_issues(
        "acme/demo", labels=("good first issue", "help wanted"), per_page=50, body_limit=30
    )
    assert [i.number for i in issues] == [1, 2, 3]
    assert set(seen_labels) == {"good first issue", "help wanted"}
    assert all(i.repo_full_name == "acme/demo" for i in issues)
    assert all("pull_request" not in i.labels for i in issues)
    assert issues[0].body.endswith("…[truncated]") and len(issues[0].body) < 80
    assert issues[2].labels == ["help wanted"]
