#!/usr/bin/env python3
"""Build UI.html — a standalone, single-file static UI reference for ScopeOS.

The file embeds the real compiled stylesheet from frontend/dist plus static
markup that mirrors every React component (same class names, same copy), with
fictional demo data for 15 representative screens.  Open UI.html directly in a
browser; no backend, network, or build step is needed to view it.

Usage:
    python scripts/build_ui_reference.py           # writes scopeos/UI.html
    python scripts/build_ui_reference.py --open    # also opens it in a browser
"""

from __future__ import annotations

import html
import json
import re
import sys
import urllib.parse
import webbrowser
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import ui_reference_data as D  # noqa: E402

OUTPUT = ROOT / "UI.html"
DIST_ASSETS = ROOT / "frontend" / "dist" / "assets"


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

def e(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def compact(n: int) -> str:
    if n < 1000:
        return str(n)
    return f"{n / 1000:.1f}".rstrip("0").rstrip(".") + "K"


def score_tier(score: int) -> str:
    if score >= 80:
        return "high"
    if score >= 60:
        return "mid"
    return "low"


def score_badge(score: int, size: str = "md") -> str:
    return (
        f'<div class="score-badge score-{size} tier-{score_tier(score)}" title="Fit score {score}/100">'
        f'<span class="score-value">{score}</span><span class="score-max">/100</span></div>'
    )


def bookmark_button(active: bool, *, with_label: bool = False, extra_class: str = "", busy: bool = False) -> str:
    classes = ["bookmark-btn"]
    if active:
        classes.append("active")
    if with_label:
        classes.append("with-label")
    if extra_class:
        classes.append(extra_class)
    label = "Remove bookmark" if active else "Bookmark issue"
    text = ""
    if with_label:
        text = f"<span>{'Saving…' if busy else 'Saved' if active else 'Save'}</span>"
    return (
        f'<button type="button" class="{" ".join(classes)}" aria-pressed="{str(active).lower()}" '
        f'aria-label="{label}" title="{label}"{" disabled" if busy else ""}>'
        f'<svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">'
        f'<path d="M6.5 3.75h11a1 1 0 0 1 1 1v15.5l-6.5-4.2-6.5 4.2V4.75a1 1 0 0 1 1-1Z" '
        f'fill="{"currentColor" if active else "none"}" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" /></svg>'
        f"{text}</button>"
    )


CHECK_SVG = (
    '<svg viewBox="0 0 16 16" width="12" height="12" aria-hidden="true">'
    '<path d="M3 8.5 6.3 12 13 4.5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />'
    "</svg>"
)
CHECK_SVG_STEP = (
    '<svg viewBox="0 0 16 16" width="12" height="12">'
    '<path d="M3 8.5 6.3 12 13 4.5" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" />'
    "</svg>"
)
ARROW_SVG = (
    '<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true">'
    '<path d="M4 10h11M11 5l5 5-5 5" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />'
    "</svg>"
)
BOOKMARK_TEXT = "Remove bookmark"


def step_label(step: str) -> str:
    return D.TRACE_STEP_LABELS.get(step, step.replace("_", " "))


def format_latency(ms) -> str:
    if ms is None:
        return "—"
    if ms < 1000:
        return f"{round(ms)}ms"
    return f"{ms / 1000:.2f}s" if ms < 10_000 else f"{ms / 1000:.1f}s"


def token_summary(trace: dict) -> str:
    p, c, t = trace.get("prompt_tokens"), trace.get("completion_tokens"), trace.get("total_tokens")
    if p is not None and c is not None and t is not None:
        return f"{p}+{c}={t} tok"
    if t is not None:
        return f"{t} tok"
    if p is not None or c is not None:
        return f"{p or 0}+{c or 0} tok"
    return "tokens n/a"


def format_prompt_messages(messages: list[dict]) -> str:
    if not messages:
        return "(no messages captured)"
    parts: list[str] = []
    for index, message in enumerate(messages, start=1):
        role = str(message.get("role") or "message").upper()
        content = message.get("content")
        if isinstance(content, str):
            body = content
        elif content is None:
            body = ""
        else:
            body = json.dumps(content, indent=2)
        parts.append(f"===== {index}. {role} =====\n{body}")
    return "\n\n".join(parts)


def escape_md(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def md_inline(text: str) -> str:
    out = escape_md(text)
    out = re.sub(r"`([^`]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", out)
    out = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)", r'<a href="\2" target="_blank" rel="noreferrer noopener">\1</a>', out)
    return out


def render_markdown(markdown: str) -> str:
    """Python port of frontend/src/lib/markdown.ts (same subset, same output)."""
    lines = (markdown or "").replace("\r\n", "\n").split("\n")
    out: list[str] = []
    paragraph: list[str] = []
    list_type: str | None = None
    code_lines: list[str] | None = None

    def flush_paragraph():
        nonlocal paragraph
        if paragraph:
            out.append(f"<p>{md_inline(' '.join(paragraph))}</p>")
            paragraph = []

    def close_list():
        nonlocal list_type
        if list_type:
            out.append(f"</{list_type}>")
            list_type = None

    def open_list(kind: str):
        nonlocal list_type
        if list_type != kind:
            close_list()
            out.append(f"<{kind}>")
            list_type = kind

    for raw_line in lines:
        line = raw_line.rstrip()
        if code_lines is not None:
            if re.match(r"^\s*```", line):
                out.append(f"<pre><code>{escape_md(chr(10).join(code_lines))}</code></pre>")
                code_lines = None
            else:
                code_lines.append(raw_line)
            continue
        if re.match(r"^\s*```", line):
            flush_paragraph()
            close_list()
            code_lines = []
            continue
        if not line.strip():
            flush_paragraph()
            close_list()
            continue
        heading = re.match(r"^\s*(#{1,6})\s+(.*)$", line)
        if heading:
            flush_paragraph()
            close_list()
            level = min(4, max(3, len(heading.group(1)) + 2))
            out.append(f"<h{level}>{md_inline(heading.group(2))}</h{level}>")
            continue
        ordered = re.match(r"^\s*\d+[.)]\s+(.*)$", line)
        if ordered:
            flush_paragraph()
            open_list("ol")
            out.append(f"<li>{md_inline(ordered.group(1))}</li>")
            continue
        bullet = re.match(r"^\s*[-*+]\s+(.*)$", line)
        if bullet:
            flush_paragraph()
            open_list("ul")
            out.append(f"<li>{md_inline(bullet.group(1))}</li>")
            continue
        paragraph.append(line.strip())

    flush_paragraph()
    close_list()
    if code_lines is not None:
        out.append(f"<pre><code>{escape_md(chr(10).join(code_lines))}</code></pre>")
    return "\n".join(out)


def newline_join(*chunks: str) -> str:
    return "\n".join(chunk for chunk in chunks if chunk)


# ---------------------------------------------------------------------------
# Derived sample records + LLM trace construction
# ---------------------------------------------------------------------------

ISSUE_BY_KEY = {issue["key"]: issue for issue in D.ISSUES}
REPO_BY_FULL_NAME = {repo["full_name"]: repo for repo in D.REPOS.values()}


def issue_url(issue: dict) -> str:
    repo = D.REPOS[issue["repo_key"]]
    return f"https://github.com/{repo['full_name']}/issues/{issue['number']}"


def repo_url(repo: dict) -> str:
    return f"https://github.com/{repo['full_name']}"


def ranked_issue(issue_key: str) -> dict:
    """Return the RankedIssue-shaped dict used by the frontend components."""
    issue = ISSUE_BY_KEY[issue_key]
    repo = D.REPOS[issue["repo_key"]]
    plan = D.PLANS.get(issue["plan_key"]) if issue["plan_key"] else None
    health = D.TERMDECK_HEALTH if issue_key == "termdeck#142" else None
    return {
        "issue": {
            "repo_full_name": repo["full_name"],
            "number": issue["number"],
            "title": issue["title"],
            "url": issue_url(issue),
            "labels": issue["labels"],
            "body": issue["body"],
            "state": "open",
            "author": issue["author"],
            "assignees": [],
            "comments_count": issue["comments"],
            "created_at": issue["created"],
            "updated_at": issue["updated"],
        },
        "repo": {
            "full_name": repo["full_name"],
            "html_url": repo_url(repo),
            "description": repo["description"],
            "stars": repo["stars"],
            "forks": repo["forks"],
            "language": repo["language"],
            "topics": repo["topics"],
            "license": repo["license"],
            "default_branch": repo["default_branch"],
        },
        "fit_score": issue["fit_score"],
        "summary": issue["summary"],
        "skills_needed": issue["skills"],
        "estimated_effort": issue["effort"],
        "red_flags": issue["red_flags"],
        "game_plan": plan,
        "health": {"rules": health} if health else None,
        # convenience display fields
        "comments": issue["comments"],
        "updated": issue["updated"],
        "author": issue["author"],
        "created": issue["created"],
        "updated_date": issue["updated_date"],
        "labels": issue["labels"],
        "key": issue_key,
    }


def top_repo(issue_keys: list[str]) -> dict:
    return {"starter_issues": [ranked_issue(key) for key in issue_keys]}


def sample_result() -> dict:
    profile = dict(D.PROFILE)
    top_repos = []
    for key in D.TOP_REPO_KEYS:
        repo = D.REPOS[key]
        starter = [ranked_issue(issue_key) for issue_key in repo["issue_keys"]]
        starter.sort(key=lambda r: -r["fit_score"])
        entry = dict(repo)
        entry["html_url"] = repo_url(repo)
        entry["starter_issues"] = starter[:3]
        top_repos.append(entry)
    repos = [
        {
            "repo": ranked_issue(D.REPOS[key]["issue_keys"][0])["repo"] if D.REPOS[key]["issue_keys"] else {
                "full_name": D.REPOS[key]["full_name"],
                "html_url": repo_url(D.REPOS[key]),
                "stars": D.REPOS[key]["stars"],
                "language": D.REPOS[key]["language"],
            },
            "issues": [ranked_issue(ik) for ik in D.REPOS[key]["issue_keys"]],
        }
        for key in D.TOP_REPO_KEYS
    ]
    return {
        "scan_id": "a1f3c9e2",
        "created_ago": "just now",
        "profile": profile,
        "repos": repos,
        "top_repos": top_repos,
        "top_picks": [ranked_issue(key) for key in D.TOP_PICK_KEYS],
        "github_queries": D.GITHUB_QUERIES,
        "web_queries": D.WEB_QUERIES,
        "stats": D.STATS,
        "warnings": D.WARNINGS,
        "trace": [],
    }


def empty_result() -> dict:
    profile = dict(D.PROFILE)
    profile["handle"] = "octocat"
    return {
        "scan_id": "e5b0c7d9",
        "created_ago": "just now",
        "profile": profile,
        "repos": [],
        "top_repos": [],
        "top_picks": [],
        "github_queries": D.GITHUB_QUERIES[:2],
        "web_queries": D.WEB_QUERIES[:1],
        "stats": {
            "discovered_issues": 21,
            "unique_repos": 6,
            "web_repos_found": 1,
            "issues_checked": 9,
            "issues_passed_filters": 0,
            "issues_scored": 0,
            "scoring_failures": 0,
            "repos_scored": 2,
            "repo_scoring_fallbacks": 0,
            "llm_calls": 3,
            "rejection_counts": {
                "below_star_minimum": 4,
                "archived_repo": 2,
                "pr_backlog_congested": 1,
                "stale_repo": 1,
                "busywork_docs_typo": 1,
            },
            "duration_seconds": 4.2,
        },
        "warnings": [
            "Only 2 repositories survived the star range, freshness, and PR-queue checks; neither had an unassigned starter issue.",
        ],
        "trace": [],
    }


def legacy_result() -> dict:
    result = sample_result()
    result["scan_id"] = "legacy-7c2f"
    result["created_ago"] = "12d ago"
    result["top_repos"] = []
    result["top_picks"] = []
    result["trace"] = []
    result["profile"] = {
        **result["profile"],
        "niche": None,
        "domains": [],
        "domain_topics": [],
    }
    result["stats"] = {
        **D.STATS,
        "repos_scored": 0,
        "repo_scoring_fallbacks": 0,
        "llm_calls": 21,
        "duration_seconds": 16.2,
    }
    return result


# ---------------------------------------------------------------------------
# Prompts + traces
# ---------------------------------------------------------------------------

RUBRIC_TEXT = (
    "Calibrated rubric: 0–39 generic/off-niche or trivial busywork; 40–64 decent tech match but generic domain or low impact; "
    "65–79 strong tech + niche match with meaningful code work; 80–89 rare high-leverage PR in a very healthy repo; "
    "90–100 unicorn match. Reward impact and niche alignment over easy or minimal changes."
)

QUERY_SYSTEM = (
    "You are ScopeOS's repo-first discovery planner. Write search queries that surface active repositories in the "
    "contributor's niche and stack. Return strict JSON only."
)

REPO_SYSTEM = (
    "You are ScopeOS's repository fit analyst. Judge how well a repository matches a contributor's skills, niche and "
    "domain, and how likely a thoughtful outside PR is to be merged. Prefer healthy, responsive projects; never reward "
    "star count alone. Return strict JSON only."
)

ISSUE_SYSTEM = (
    "You are ScopeOS's open-source issue triage analyst. You score how worthwhile an issue is for a specific contributor. "
    "Real code work, impact, and niche alignment matter more than how easy a task is; translations, typos, docs wording, "
    "version bumps and generic 'good first issue' meta tickets are busywork. Return strict JSON only."
)

PLAN_SYSTEM = (
    "You are a senior open-source maintainer helping a first-time contributor land a clean, focused PR. Be concrete, "
    "cite real file paths and verification commands, and keep the plan small. Return strict JSON only."
)


def speed_text(repo: dict) -> str:
    labels = {"fast": "Fast reviews", "moderate": "Moderate reviews", "slow": "Slow reviews", "unknown": "Review speed unknown"}
    label = labels.get(repo["maintainer_speed"], "Review speed unknown")
    hours = repo["median_merge_hours"]
    if repo["maintainer_speed"] == "unknown" or hours is None:
        return label
    if hours < 1:
        duration = f"{max(1, round(hours * 60))}m"
    elif hours < 48:
        duration = f"{hours:.1f}h" if hours < 10 else f"{hours:.0f}h"
    else:
        duration = f"{hours / 24:.1f}d"
    return f"{label} · median {duration}"


def friendliness_text(rate) -> str:
    if rate is None:
        return "Merge rate unknown"
    return f"{round(rate * 100)}% outside PRs merged"


def open_prs_text(open_prs) -> str:
    if open_prs is None:
        return "PR queue unknown"
    return "100+ open PRs" if open_prs >= 100 else f"{open_prs} open PR{'s' if open_prs != 1 else ''}"


def repo_signals_sentence(repo: dict) -> str:
    contrib = f"{repo['contributing_path']} present" if repo["has_contributing"] else "no CONTRIBUTING file"
    commits = "commits unknown" if repo["commits_last_30d"] is None else f"{repo['commits_last_30d']} commits / 30d"
    return (
        f"Review speed: {speed_text(repo)}; first-time friendliness: {friendliness_text(repo['first_time_friendliness'])} "
        f"({repo['outside_merged_prs']} of {repo['merged_prs_sampled']} merged PRs from outside contributors, "
        f"{repo['closed_prs_sampled']} closed PRs sampled); activity: {commits}; open PRs: {open_prs_text(repo['open_prs'])}; "
        f"{contrib}; {repo['open_beginner_issues_count']} open beginner issues."
    )


def query_user_prompt() -> str:
    p = D.PROFILE
    return (
        "Build a repo-first discovery plan for this contributor.\n\n"
        f"Handle: @{p['handle']}\n"
        f"Skills: {', '.join(p['skills'])}\n"
        f"Niche / focus: {p['niche']}\n"
        f"Inferred domains: {', '.join(p['domains'])}\n"
        f"Relevant GitHub topic tags: {', '.join(p['domain_topics'])}\n\n"
        "Star policy: sweet spot 50–5,000 stars; exclude repos with 100+ open PRs.\n"
        "Prefer real code work; skip translation-only, typo/docs-wording, version-bump, and generic "
        "\"good first issue\" meta tickets unless explicitly requested.\n\n"
        "Return strict JSON:\n"
        "{\"repo_queries\": [\"...\"], \"github_queries\": [\"...\"], \"web_queries\": [\"...\"]}"
    )


def repo_user_prompt(repo: dict) -> str:
    p = D.PROFILE
    topics = ", ".join(repo["topics"])
    return (
        "Score this repository for the contributor.\n\n"
        f"Repository: {repo['full_name']} ({repo_url(repo)})\n"
        f"Description: {repo['description']}\n"
        f"Language: {repo['language']} · Stars: {repo['stars']} · Forks: {repo['forks']} · License: {repo['license']}\n"
        f"Topics: {topics}\n"
        f"Signals: {repo_signals_sentence(repo)}\n"
        f"Contributor skills: {', '.join(p['skills'])}\n"
        f"Niche / focus: {p['niche']}\n"
        f"Domains: {', '.join(p['domains'])}\n\n"
        f"{RUBRIC_TEXT}\n"
        "Return strict JSON: {\"repo_fit_score\": 0-100, \"why_contribute\": \"1-2 sentences for the contributor\"}"
    )


def issue_user_prompt(issue: dict) -> str:
    p = D.PROFILE
    repo = D.REPOS[issue["repo_key"]]
    labels = ", ".join(issue["labels"])
    body = issue["body"]
    if len(body) > 1200:
        body = body[:1197] + "…"
    return (
        "Score this open-source issue for the contributor.\n\n"
        f"Repository: {repo['full_name']} — repo fit {repo['repo_fit_score']}/100 · {repo['language']} · {repo['stars']} stars · {speed_text(repo)}\n"
        f"Issue #{issue['number']}: {issue['title']}\n"
        f"URL: {issue_url(issue)}\n"
        f"Labels: {labels}\n"
        f"Body (truncated to 1200 chars):\n{body}\n\n"
        f"Contributor skills: {', '.join(p['skills'])}\n"
        f"Niche / focus: {p['niche']}\n"
        f"Inferred domains: {', '.join(p['domains'])}\n\n"
        "Deterministic pre-screen: title/body look like real code work (no translation, docs/typo, version-bump, or meta-ticket pattern).\n"
        f"{RUBRIC_TEXT}\n"
        "Return strict JSON:\n"
        "{\"fit_score\": 0-100, \"summary\": \"2 short sentences aimed at the contributor\", "
        "\"skills_needed\": [\"...\"], \"estimated_effort\": \"<1h | 1-3h | 3-8h | >1 day\", \"red_flags\": [\"...\"]}"
    )


def plan_user_prompt(issue: dict) -> str:
    p = D.PROFILE
    repo = D.REPOS[issue["repo_key"]]
    plan = D.PLANS[issue["plan_key"]]
    files = plan["files_to_read"]
    tree = ", ".join(files + ["README.md", "CONTRIBUTING.md"])
    excerpt = repo["contributing_excerpt"] or "(no CONTRIBUTING file detected)"
    return (
        "Draft a focused PR game plan for this issue.\n\n"
        f"Repository: {repo['full_name']} ({repo_url(repo)}) · default branch {repo['default_branch']}\n"
        f"Issue #{issue['number']}: {issue['title']}\n"
        f"URL: {issue_url(issue)}\n"
        f"Body (truncated to 1200 chars):\n{issue['body'][:1200]}\n\n"
        f"Repository tree (excerpt): {tree}\n\n"
        f"CONTRIBUTING excerpt:\n{excerpt}\n\n"
        f"Contributor skills: {', '.join(p['skills'])}\n"
        f"Niche / focus: {p['niche']}\n\n"
        "Return strict JSON: {\"steps_markdown\": \"markdown with concrete file paths, ordered steps and verification commands\", "
        "\"files_to_read\": [\"...\"]}"
    )


def make_trace(step: str, target: str | None, latency_ms: int, prompt_tokens, completion_tokens,
               messages: list[dict], raw_response: str, *, status: str = "ok", error: str | None = None) -> dict:
    total = None
    if prompt_tokens is not None and completion_tokens is not None:
        total = prompt_tokens + completion_tokens
    return {
        "step": step,
        "target": target,
        "model": D.MODEL,
        "messages": messages,
        "raw_response": raw_response,
        "latency_ms": latency_ms,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total,
        "status": status,
        "error": error,
    }


def build_traces() -> list[dict]:
    traces: list[dict] = []

    # 1. Query plan -----------------------------------------------------------
    query_raw_obj = {
        "repo_queries": [
            "topic:cli language:Python good-first-issues:>0",
            "topic:self-hosted language:Rust good-first-issues:>0",
            "topic:observability language:TypeScript good-first-issues:>0",
        ],
        "github_queries": D.GITHUB_QUERIES,
        "web_queries": D.WEB_QUERIES,
    }
    traces.append(make_trace(
        "query_gen", None, 1380, 412, 186,
        [{"role": "system", "content": QUERY_SYSTEM}, {"role": "user", "content": query_user_prompt()}],
        json.dumps(query_raw_obj, indent=2),
    ))

    # 2. Repo scoring (9 repos; envsync fails twice and falls back to heuristic)
    repo_trace_specs = {
        "termdeck": (2080, 780, 240),
        "flagctl": (1840, 760, 220),
        "pulseboard": (2210, 820, 250),
        "smithy": (1760, 790, 210),
        "trailwatch": (1590, 740, 200),
        "lintpack": (1480, 720, 190),
        "stacklite": (1650, 750, 215),
    }
    for key, (latency, pt, ct) in repo_trace_specs.items():
        repo = D.REPOS[key]
        raw_obj = {"repo_fit_score": repo["repo_fit_score"], "why_contribute": repo["why_contribute"]}
        traces.append(make_trace(
            "repo_scoring", repo["full_name"], latency, pt, ct,
            [{"role": "system", "content": REPO_SYSTEM}, {"role": "user", "content": repo_user_prompt(repo)}],
            json.dumps(raw_obj, indent=2),
        ))

    envsync = D.REPOS["envsync"]
    envsync_user = repo_user_prompt(envsync)
    malformed = '{"repo_fit_score": 58, "why_contribute": "Early-stage Rust CLI in your niche, but no merged outside PRs were found'
    traces.append(make_trace(
        "repo_scoring", envsync["full_name"], 1930, 760, 180,
        [{"role": "system", "content": REPO_SYSTEM}, {"role": "user", "content": envsync_user}],
        malformed,
        status="error",
        error="LLM returned invalid JSON: Unterminated string starting at: line 1 column 75 (char 74)",
    ))
    traces.append(make_trace(
        "repo_scoring", envsync["full_name"], 2010, 770, None,
        [
            {"role": "system", "content": REPO_SYSTEM},
            {"role": "user", "content": envsync_user},
            {"role": "assistant", "content": malformed},
            {"role": "user", "content": "Your previous response was not valid JSON. Reply with ONLY the corrected JSON object, no prose."},
        ],
        "I'm sorry, but I can't produce a reliable score for this repository without more signal data.",
        status="error",
        error="LLM returned invalid JSON after repair attempt: Expecting value: line 1 column 1 (char 0)",
    ))
    reqlog = D.REPOS["reqlog"]
    traces.append(make_trace(
        "repo_scoring", reqlog["full_name"], 1410, 730, 195,
        [{"role": "system", "content": REPO_SYSTEM}, {"role": "user", "content": repo_user_prompt(reqlog)}],
        json.dumps({"repo_fit_score": reqlog["repo_fit_score"], "why_contribute": reqlog["why_contribute"]}, indent=2),
    ))

    # 3. Issue scoring (one trace per surviving issue) -------------------------
    issue_trace_specs = {
        "termdeck#142": (1690, 940, 310),
        "termdeck#157": (1420, 905, 275),
        "termdeck#163": (1510, 920, 290),
        "flagctl#88": (1620, 930, 300),
        "flagctl#91": (1470, 915, 280),
        "flagctl#97": (1260, 890, 255),
        "pulseboard#203": (1740, 955, 320),
        "pulseboard#219": (1580, 940, 305),
        "pulseboard#226": (1340, 910, 270),
        "pulseboard#231": (1390, 925, 285),
        "smithy#64": (1530, 935, 300),
        "smithy#70": (1310, 900, 265),
    }
    for issue in D.ISSUES:
        latency, pt, ct = issue_trace_specs[issue["key"]]
        raw_obj = {
            "fit_score": issue["fit_score"],
            "summary": issue["summary"],
            "skills_needed": issue["skills"],
            "estimated_effort": issue["effort"],
            "red_flags": issue["red_flags"],
        }
        raw = json.dumps(raw_obj, indent=2)
        if issue["key"] == "termdeck#142":
            # Keep a think block in the raw response to demonstrate that parsing
            # strips it while the trace stores the model's exact output.
            raw = (
                "We need to score this issue against the contributor's niche. The issue asks for a compact TUI layout mode: "
                "it touches widget sizing, a config field, a keybinding, and snapshot tests, so it is real code work rather "
                "than busywork. The repository is small enough to review quickly and matches the contributor's CLI and "
                "self-hosted focus. Rewarding impact and niche fit over ease puts this in the rare high-leverage band (80–89).\n\n"
                + raw
            )
        traces.append(make_trace(
            "issue_scoring", f"{D.REPOS[issue['repo_key']]['full_name']}#{issue['number']}", latency, pt, ct,
            [{"role": "system", "content": ISSUE_SYSTEM}, {"role": "user", "content": issue_user_prompt(issue)}],
            raw,
        ))

    # 4. Game plans for the top 3 picks ----------------------------------------
    plan_trace_specs = {
        "termdeck#142": (3210, 1180, 520),
        "flagctl#88": (2860, 1090, 480),
        "pulseboard#203": (2980, 1120, 495),
    }
    for issue_key in D.TOP_PICK_KEYS:
        issue = ISSUE_BY_KEY[issue_key]
        plan = D.PLANS[issue["plan_key"]]
        latency, pt, ct = plan_trace_specs[issue_key]
        raw_obj = {"steps_markdown": plan["steps_markdown"], "files_to_read": plan["files_to_read"]}
        traces.append(make_trace(
            "game_plan", f"{D.REPOS[issue['repo_key']]['full_name']}#{issue['number']}", latency, pt, ct,
            [{"role": "system", "content": PLAN_SYSTEM}, {"role": "user", "content": plan_user_prompt(issue)}],
            json.dumps(raw_obj, indent=2, ensure_ascii=False),
        ))

    return traces


ALL_TRACES = build_traces()
assert len(ALL_TRACES) == D.STATS["llm_calls"], (len(ALL_TRACES), D.STATS["llm_calls"])


def scan_error_trace() -> dict:
    issue = ISSUE_BY_KEY["termdeck#142"]
    return make_trace(
        "issue_scoring", "acme/termdeck#142", 60210, None, None,
        [{"role": "system", "content": ISSUE_SYSTEM}, {"role": "user", "content": issue_user_prompt(issue)}],
        "",
        status="error",
        error="LLM request failed after 3 attempts: connection timed out (30s read timeout)",
    )


# ---------------------------------------------------------------------------
# App chrome: header, footer, hero, search form, how-it-works
# ---------------------------------------------------------------------------

BRAND_SVG = (
    '<svg viewBox="0 0 32 32" width="28" height="28">'
    '<circle cx="16" cy="16" r="12.5" fill="none" stroke="currentColor" strokeWidth="2.2" opacity="0.45" />'
    '<circle cx="16" cy="16" r="6" fill="none" stroke="currentColor" strokeWidth="2.4" />'
    '<circle cx="16" cy="16" r="2.2" fill="currentColor" />'
    '<path d="M16 2v4M16 26v4M2 16h4M26 16h4" stroke="currentColor" strokeWidth="2.4" strokeLinecap="round" />'
    "</svg>"
)

GEAR_SVG = (
    '<svg viewBox="0 0 20 20" width="15" height="15" aria-hidden="true">'
    '<path d="M10 6.8a3.2 3.2 0 1 0 0 6.4 3.2 3.2 0 0 0 0-6.4Zm7.1 4.2v-2l-1.9-.4a5.4 5.4 0 0 0-.6-1.4l1.1-1.6-1.4-1.4-1.6 1.1a5.4 5.4 0 0 0-1.4-.6L10.9 3h-2l-.4 1.9a5.4 5.4 0 0 0-1.4.6L5.5 4.4 4.1 5.8l1.1 1.6a5.4 5.4 0 0 0-.6 1.4L2.9 9v2l1.9.4c.14.5.34.97.6 1.4l-1.1 1.6 1.4 1.4 1.6-1.1c.43.26.9.46 1.4.6l.4 1.9h2l.4-1.9c.5-.14.97-.34 1.4-.6l1.6 1.1 1.4-1.4-1.1-1.6c.26-.43.46-.9.6-1.4l1.8-.4Z" '
    'fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" /></svg>'
)

CLOSE_SVG = (
    '<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true">'
    '<path d="M5 5l10 10M15 5 5 15" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>'
)


def header(active: str, *, scan_target: str = "home", saved_target: str = "saved",
           history_target: str = "history", settings_target: str = "settings",
           saved_count: int = 3, history_count: int = 4) -> str:
    def tab(tab_id: str, label: str, target: str, count: int | None = None) -> str:
        count_html = f' <span class="nav-count">{count}</span>' if count else ""
        active_class = " active" if active == tab_id else ""
        return f'<button type="button" class="nav-tab{active_class}" data-ref-screen="{target}">{label}{count_html}</button>'

    return f"""<header class="site-header">
  <div class="container header-inner">
    <button type="button" class="brand" data-ref-screen="{scan_target}" aria-label="ScopeOS home">
      <span class="brand-mark" aria-hidden="true">{BRAND_SVG}</span>
      <span class="brand-text">Scope<span>OS</span></span>
    </button>
    <nav class="nav-tabs" aria-label="Primary">
      {tab("scan", "Scan", scan_target)}
      {tab("saved", "Saved", saved_target, saved_count)}
      {tab("history", "History", history_target, history_count)}
    </nav>
    <div class="header-actions">
      <span class="llm-pill ok" title="https://api.groq.com/openai/v1 · 412 ms round-trip">
        <span class="dot" aria-hidden="true"></span>
        <span class="llm-model">{D.MODEL}</span>
      </span>
      <button type="button" class="settings-btn" data-ref-screen="{settings_target}" aria-haspopup="dialog" aria-expanded="false">
        {GEAR_SVG}
        Settings
      </button>
    </div>
  </div>
</header>"""


def footer() -> str:
    return """<footer class="site-footer">
  <div class="container footer-inner">
    <span><strong>ScopeOS</strong> — deterministic health filters in Python, ranking via any OpenAI-compatible LLM.</span>
    <span class="footer-meta">Model: llama-3.3-70b-versatile · GitHub token: yes · Storage: Supabase · Web search: on</span>
  </div>
</footer>"""


def app(active: str, main_html: str, *, scan_target: str = "home", extra_after: str = "",
        saved_count: int = 3, history_count: int = 4) -> str:
    return f"""<div class="app">
{header(active, scan_target=scan_target, saved_count=saved_count, history_count=history_count)}
<main class="container main">
{main_html}
</main>
{footer()}
{extra_after}
</div>"""


def hero(compact: bool, form_html: str) -> str:
    copy = ""
    if not compact:
        copy = """<div class="hero-copy">
  <span class="eyebrow">LLM-agnostic open-source contribution finder</span>
  <h1>Find your next <span class="grad">mergeable</span> contribution.</h1>
  <p>ScopeOS searches repositories first, drops stale, congested or closed-off projects with deterministic health checks, weighs real PR acceptance odds, then scores each repo and surviving issue against your stack — with any model you plug in.</p>
</div>"""
    cls = "hero compact" if compact else "hero"
    return f'<section class="{cls}">\n{copy}\n{form_html}\n</section>'


def search_form(form: dict, uid: str, *, busy: bool = False, error: str | None = None) -> str:
    dis = " disabled" if busy else ""
    handle = form["handle"]
    selected = list(form["skills"])
    niche = form["niche"]
    niche_terms = [term.strip().lower() for term in niche.split(",") if term.strip()]
    include_busywork = bool(form["include_busywork"])
    include_mega = bool(form["include_mega"])
    max_stars = form["max_stars"]

    all_chips = list(D.SUGGESTED_SKILLS)
    for skill in selected:
        if not any(skill.lower() == existing.lower() for existing in all_chips):
            all_chips.append(skill)

    chip_html = []
    for skill in all_chips:
        active = any(skill.lower() == item.lower() for item in selected)
        is_custom = skill not in D.SUGGESTED_SKILLS
        classes = "chip" + (" active" if active else "") + (" custom" if is_custom else "")
        chip_html.append(
            f'<button type="button" class="{classes}" aria-pressed="{str(active).lower()}"{dis}>{CHECK_SVG if active else ""}{e(skill)}</button>'
        )

    niche_chip_html = []
    for tag in D.QUICK_NICHE_TAGS:
        active = any(tag.lower() == term for term in niche_terms)
        classes = "chip niche-chip" + (" active" if active else "")
        niche_chip_html.append(
            f'<button type="button" class="{classes}" aria-pressed="{str(active).lower()}"{dis}>{CHECK_SVG if active else ""}{e(tag)}</button>'
        )

    skills_label = f"{len(selected)} selected" if selected else "pick a few"
    error_html = f'<div class="banner error" role="alert">{e(error)}</div>' if error else ""
    if busy:
        submit_content = '<span class="spinner" aria-hidden="true"></span> Scanning…'
    else:
        submit_content = f"Find my repos {ARROW_SVG}"

    return f"""<form class="search-card" onsubmit="return false">
  <div class="field">
    <label for="gh-handle-{uid}" class="field-label">GitHub handle <span class="field-optional">optional — infers your stack from public repos</span></label>
    <div class="handle-input-wrap">
      <span class="handle-prefix">@</span>
      <input id="gh-handle-{uid}" class="handle-input" type="text" inputmode="text" autocomplete="off" autocapitalize="none" spellcheck="false" placeholder="octocat" value="{e(handle)}"{dis}>
    </div>
  </div>

  <div class="field">
    <div class="field-label-row">
      <span class="field-label">Skills &amp; tools <span class="field-optional">{skills_label}</span></span>
    </div>
    <div class="chips" role="group" aria-label="Skill suggestions">
      {"".join(chip_html)}
    </div>
    <div class="custom-skill-row">
      <input class="custom-skill-input" type="text" placeholder="Add another skill (e.g. Svelte, Kubernetes) — press Enter" value=""{dis} aria-label="Add a custom skill">
      <button type="button" class="btn btn-ghost btn-sm" disabled>Add skill</button>
    </div>
  </div>

  <div class="field">
    <div class="field-label-row">
      <label for="niche-focus-{uid}" class="field-label">Niche / focus <span class="field-optional">optional — steers discovery and scoring toward your domain</span></label>
    </div>
    <div class="chips niche-chips" role="group" aria-label="Quick niche tags">
      {"".join(niche_chip_html)}
    </div>
    <input id="niche-focus-{uid}" class="niche-input" type="text" maxlength="300" autocomplete="off" placeholder="e.g. CLI tools for Rust, self-hosted observability, Godot plugins" value="{e(niche)}"{dis} aria-describedby="niche-hint-{uid}">
    <div class="niche-options">
      <label class="toggle-field{' active' if include_busywork else ''}">
        <input type="checkbox"{' checked' if include_busywork else ''}{dis}>
        <span>Include low-value docs / translation / meta tasks</span>
      </label>
    </div>
    <p class="star-hint" id="niche-hint-{uid}">Repo descriptions, topics and READMEs infer your domains too. By default ScopeOS skips translation-only, typo / docs-wording, version-bump and “good first issue” meta-tickets unless you ask for them here or in your niche.</p>
  </div>

  <div class="field">
    <div class="field-label-row">
      <label for="max-stars-{uid}" class="field-label">Star range <span class="field-optional">default sweet spot 50–5,000 · mega-repos (20k+) excluded</span></label>
    </div>
    <div class="star-filter-row">
      <div class="star-input-wrap">
        <span class="star-prefix">★ max</span>
        <input id="max-stars-{uid}" class="star-input" type="number" inputmode="numeric" min="50" max="1000000" step="50" placeholder="5000" value="{e(max_stars)}"{dis}>
      </div>
      <label class="toggle-field{' active' if include_mega else ''}">
        <input type="checkbox"{' checked' if include_mega else ''}{dis}>
        <span>Include mega-repos (20k+ stars)</span>
      </label>
    </div>
    <p class="star-hint">Repos under 50★ are always skipped. 5k–20k★ projects are allowed but ranked below smaller, active ones — and repos with 100+ open PRs are filtered out.</p>
  </div>

  {error_html}

  <div class="search-actions">
    <button type="submit" class="btn btn-primary btn-lg"{dis}>{submit_content}</button>
    <p class="search-hint">Searches repositories first → filters by star range, PR queue, stale docs and assignment → scores each repo and surviving issue with <strong>{D.MODEL}</strong>.</p>
  </div>
</form>"""


def how_it_works() -> str:
    steps = [
        ("01", "Profile ingestion", "Drop in a GitHub handle, pick skills, or both. Public repositories are scanned to infer the languages and tools you actually work with."),
        ("02", "Repo-first discovery", "The model writes repository-search queries; the pipeline enforces the star sweet spot (50–5,000 by default, mega-repos gated), freshness, and non-archived filters, then expands the best repos into beginner issues. Web search still surfaces newer projects."),
        ("03", "Health checks &amp; PR odds", "Plain Python drops stale or archived repos, assigned issues, linked open PRs, quiet maintainers, missing setup docs, and repos with 100+ open PRs. It also measures median merge time, how often outside contributors get merged, recent commits, and CONTRIBUTING guidance."),
        ("04", "Repo + issue AI scoring", "Each repo gets an LLM fit score and why-contribute blurb, adjusted deterministically by its PR odds. Then every surviving issue is scored on its own strict-JSON call. Top picks get step-by-step game plans."),
    ]
    modes = [
        ("Cloud API", "Groq · Gemini · OpenAI (any OpenAI-compatible endpoint)"),
        ("Local LLM", "Ollama · llama.cpp · vLLM on localhost"),
        ("Tunneled cloud model", "Cloudflare Tunnel / SSH → same localhost-style base URL"),
    ]
    step_html = "".join(
        f'<article class="how-card"><span class="how-number">{num}</span><h3>{title}</h3><p>{text}</p></article>'
        for num, title, text in steps
    )
    mode_html = "".join(
        f'<div class="mode-card" title="{e(detail)}"><strong>{e(label)}</strong><span>{e(detail)}</span></div>'
        for label, detail in modes
    )
    return f"""<section class="how-it-works">
  <div class="section-heading">
    <h2><span class="section-kicker">How the pipeline works</span> Repo-first, one honest score</h2>
    <p>Models never decide whether a repository is stale or congested — Python does that. Repo fit and each issue are scored separately so smaller local models stay accurate.</p>
  </div>
  <div class="steps-grid">{step_html}</div>
  <div class="modes-strip">
    <span class="modes-title">Bring any model — swap three env vars</span>
    <div class="modes-list">{mode_html}</div>
  </div>
</section>"""


# ---------------------------------------------------------------------------
# AI Trace viewer
# ---------------------------------------------------------------------------

def trace_viewer(traces: list[dict], *, live: bool = False, open: bool = True,
                 expanded: set[int] | frozenset[int] = frozenset(),
                 list_max_height: str | None = None) -> str:
    error_count = sum(1 for trace in traces if trace["status"] == "error")
    count_label = f"{len(traces)} call{'s' if len(traces) != 1 else ''}"
    errors_html = (
        f'<span class="trace-toggle-errors">{error_count} error{"s" if error_count != 1 else ""}</span>' if error_count else ""
    )
    live_html = '<span class="trace-live-dot" title="Updating live" aria-label="Updating live"></span>' if live else ""
    cls = "trace-viewer live" if live else "trace-viewer"
    toggle_text = f"{'Hide' if open else 'Show'} AI I/O ({count_label})"

    items_html: list[str] = []
    for index, trace in enumerate(traces):
        is_error = trace["status"] == "error"
        is_expanded = index in expanded
        item_classes = "trace-item" + (" trace-error" if is_error else "") + (" expanded" if is_expanded else "")
        target = trace.get("target") or "scan-wide"
        raw = trace.get("raw_response") or ""
        placeholder = "(empty response — the call failed before any content was returned)"
        raw_display = raw if raw else placeholder
        prompt_text = format_prompt_messages(trace.get("messages") or [])
        error_text = f'<div class="trace-error-text">Error: {e(trace["error"])}</div>' if trace.get("error") else ""
        items_html.append(f"""<div class="{item_classes}">
  <button type="button" class="trace-row" aria-expanded="{str(is_expanded).lower()}">
    <span class="trace-index">#{index + 1}</span>
    <span class="trace-badge trace-step{' error' if is_error else ''}" title="step={e(trace['step'])}">{e(step_label(trace['step']))}</span>
    <span class="trace-target" title="{e(target) if trace.get('target') else 'scan-wide call'}">{e(target)}</span>
    <span class="trace-metric" title="Latency">{format_latency(trace['latency_ms'])}</span>
    <span class="trace-metric" title="Prompt + completion = total tokens">{token_summary(trace)}</span>
    <span class="trace-status {'error' if is_error else 'ok'}">{'error' if is_error else 'ok'}</span>
    <span class="trace-caret" aria-hidden="true">{'▾' if is_expanded else '▸'}</span>
  </button>
  <div class="trace-detail"{'' if is_expanded else ' hidden'}>
    <div class="trace-detail-meta">
      <span>step <code>{e(trace['step'])}</code></span>
      <span>model <code>{e(trace['model'])}</code></span>
      <span>target <code>{e(target)}</code></span>
    </div>
    {error_text}
    <div class="trace-block">
      <div class="trace-block-head">
        <span>Prompt Sent</span>
        <button type="button" class="trace-copy" data-copy>Copy</button>
      </div>
      <pre class="trace-pre">{e(prompt_text)}</pre>
    </div>
    <div class="trace-block">
      <div class="trace-block-head">
        <span>Raw Response Received</span>
        <button type="button" class="trace-copy" data-copy{' disabled' if not raw else ''}>Copy</button>
      </div>
      <pre class="trace-pre trace-pre-raw">{e(raw_display)}</pre>
    </div>
  </div>
</div>""")

    style = f' style="max-height: {list_max_height}"' if list_max_height else ""
    panel = f"""<div class="trace-panel"{'' if open else ' hidden'}>
  <div class="trace-list"{style}>
    {newline_join(*items_html)}
  </div>
</div>"""
    return f"""<div class="{cls}" data-count-label="{count_label}">
  <button type="button" class="trace-toggle" aria-expanded="{str(open).lower()}" data-trace-toggle>
    <span class="trace-toggle-caret" aria-hidden="true">{'▾' if open else '▸'}</span>
    <span data-trace-label>{toggle_text}</span>
    {errors_html}
    {live_html}
  </button>
  {panel}
</div>"""


# ---------------------------------------------------------------------------
# Scan progress panel
# ---------------------------------------------------------------------------

STAGES = [
    ("profile", "Profile"),
    ("discovery", "Discover"),
    ("filtering", "Health filters"),
    ("repo_scoring", "Repo scores"),
    ("scoring", "Issue ranking"),
    ("game_plans", "Game plans"),
]


def progress_panel(events: list[dict], status: str, *, error: str | None = None,
                   traces: list[dict] | None = None, trace_open: bool = True,
                   trace_expanded: set[int] | frozenset[int] = frozenset(),
                   trace_max_height: str | None = "none") -> str:
    stage_ids = [stage_id for stage_id, _ in STAGES]
    active_index = -1
    for event in reversed(events):
        if event["stage"] in stage_ids:
            active_index = stage_ids.index(event["stage"])
            break
    messages = [event for event in events if event["type"] != "llm_trace" and event.get("message")]
    scored_count = sum(1 for event in events if event["type"] == "issue_scored")
    repos_scored_count = sum(1 for event in events if event["type"] == "repo_scored")
    current = len(STAGES) - 1 if status == "done" else active_index
    if status == "done":
        progress_percent = 100
    elif status == "queued" or current < 0:
        progress_percent = 4
    else:
        progress_percent = min(96, round(((current + 0.5) / len(STAGES)) * 100))

    def step_state(index: int) -> str:
        if status == "done":
            return "done"
        if status == "error" and index == current:
            return "error"
        if index < current:
            return "done"
        if index == current:
            return "active"
        return "pending"

    if status == "error":
        title = "Scan stopped"
        subtitle = error or "Something went wrong."
        pulse_class = "pulse-dot danger"
    else:
        title = "Scanning open source…"
        pulse_class = "pulse-dot"
        if status == "queued":
            subtitle = "Queued — starting the pipeline."
        else:
            subtitle = (
                f"{repos_scored_count} repo{'s' if repos_scored_count != 1 else ''} · "
                f"{scored_count} issue{'s' if scored_count != 1 else ''} scored so far."
            )

    steps_html = []
    for index, (stage_id, label) in enumerate(STAGES):
        state = step_state(index)
        if state == "done":
            dot = CHECK_SVG_STEP
        elif state == "error":
            dot = "!"
        else:
            dot = str(index + 1)
        steps_html.append(
            f'<li class="step step-{state}"><span class="step-dot" aria-hidden="true">{dot}</span>'
            f'<span class="step-label">{label}</span></li>'
        )

    log_lines = []
    for event in messages[-10:]:
        if event["type"] == "issue_scored":
            stage_label = f'{event.get("data", {}).get("fit_score", "")}/100'
        elif event["type"] == "repo_scored":
            stage_label = f'{event.get("data", {}).get("repo_fit_score", "")}/100'
        else:
            stage_label = event["stage"]
        log_lines.append(
            f'<div class="log-line type-{e(event["type"])}"><span class="log-stage">{e(stage_label)}</span>'
            f'<span class="log-msg">{e(event["message"])}</span></div>'
        )

    error_banner = ""
    if status == "error" and error:
        error_banner = f'<div class="banner error" role="alert"><strong>Scan failed:</strong> {e(error)}</div>'

    trace_html = ""
    if traces:
        trace_html = trace_viewer(
            traces,
            live=status in ("running", "queued"),
            open=trace_open,
            expanded=trace_expanded,
            list_max_height=trace_max_height,
        )

    return f"""<section class="progress-panel" aria-live="polite">
  <div class="progress-head">
    <div class="progress-title">
      <span class="{pulse_class}" aria-hidden="true"></span>
      <div>
        <h2>{title}</h2>
        <p>{e(subtitle)}</p>
      </div>
    </div>
    <span class="progress-percent">{progress_percent}%</span>
  </div>

  <div class="progress-bar" role="progressbar" aria-valuenow="{progress_percent}" aria-valuemin="0" aria-valuemax="100">
    <div class="progress-bar-fill{' danger' if status == 'error' else ''}" style="width: {progress_percent}%"></div>
  </div>

  <ol class="stepper">
    {"".join(steps_html)}
  </ol>

  {error_banner}

  <div class="log" data-autoscroll-log>
    {"".join(log_lines) if log_lines else '<div class="log-empty">Connecting to the pipeline…</div>'}
  </div>

  {trace_html}
</section>"""


# ---------------------------------------------------------------------------
# Results: top picks, repo cards, issue rows, flat list
# ---------------------------------------------------------------------------

LANGUAGE_COLORS = {
    "Python": "#3572A5",
    "TypeScript": "#3178c6",
    "JavaScript": "#f1e05a",
    "Rust": "#dea584",
    "Go": "#00ADD8",
    "Java": "#b07219",
    "C#": "#178600",
    "C++": "#f34b7d",
    "C": "#555555",
    "Ruby": "#701516",
    "PHP": "#4F5D95",
    "GDScript": "#355570",
    "HTML": "#e34c26",
    "CSS": "#563d7c",
    "Vue": "#41b883",
    "Svelte": "#ff3e00",
    "Dart": "#00B4AB",
    "Kotlin": "#A97BFF",
    "Swift": "#F05138",
}

REPO_SVG = (
    '<svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true">'
    '<path fill="currentColor" d="M2 2.5A2.5 2.5 0 0 1 4.5 0h8Z M4.5 0A2.5 2.5 0 0 0 2 2.5v11A2.5 2.5 0 0 0 4.5 16h8a1 1 0 0 0 1-1V3.5a1 1 0 0 0-1-1h-8a.5.5 0 0 1 0-1h8.5A1.5 1.5 0 0 0 11.5 0Z" /></svg>'
)


def friendliness_class(rate) -> str:
    if rate is None:
        return "neutral"
    if rate >= 0.5:
        return "good"
    if rate < 0.25:
        return "warn"
    return "neutral"


def activity_class(commits) -> str:
    if commits is None:
        return "neutral"
    if commits == 0:
        return "warn"
    if commits >= 5:
        return "good"
    return "neutral"


def backlog_class(open_prs) -> str:
    if open_prs is None:
        return "neutral"
    if open_prs >= 100:
        return "warn"
    if open_prs <= 20:
        return "good"
    return "neutral"


def issue_row(ranked: dict, *, show_repo_line: bool = False, bookmarked: bool = False) -> str:
    issue = ranked["issue"]
    repo = ranked["repo"]
    red_flags = ranked["red_flags"]
    tags = [f'<span class="pill pill-effort" title="Estimated effort">⏱ {e(ranked["estimated_effort"])}</span>']
    tags += [f'<span class="pill pill-skill">{e(skill)}</span>' for skill in ranked["skills_needed"][:4]]
    if red_flags:
        count = len(red_flags)
        tags.append(
            f'<span class="pill pill-warn" title="{e("; ".join(red_flags))}">⚠ {count} red flag{"s" if count != 1 else ""}</span>'
        )
    if ranked["comments"] > 0:
        tags.append(f'<span class="issue-comment-count">💬 {ranked["comments"]}</span>')
    if ranked["updated"]:
        tags.append(f'<span class="issue-comment-count">{e(ranked["updated"])}</span>')

    repo_line = ""
    if show_repo_line:
        lang = f'<span>· {e(repo["language"])}</span>' if repo.get("language") else ""
        repo_line = (
            f'<div class="issue-repo-line"><a class="issue-repo-link" href="{repo["html_url"]}" target="_blank" rel="noreferrer noopener">{e(repo["full_name"])}</a>'
            f'<span>· ★ {compact(repo["stars"])}</span>{lang}</div>'
        )
    action_label = "Game plan" if ranked.get("game_plan") else "Details"
    return f"""<li class="issue-row">
  {score_badge(ranked["fit_score"], "sm")}
  <div class="issue-main">
    <a class="issue-title" href="{issue['url']}" target="_blank" rel="noreferrer noopener">{e(issue['title'])} <span class="issue-number">#{issue['number']}</span></a>
    {repo_line}
    <p class="issue-summary">{e(ranked['summary'])}</p>
    <div class="issue-tags">{"".join(tags)}</div>
  </div>
  <div class="issue-actions">
    <button type="button" class="btn btn-ghost btn-sm">{action_label}</button>
    {bookmark_button(bookmarked)}
  </div>
</li>"""


def contributing_box(repo: dict) -> str:
    contributing_url = None
    if repo["has_contributing"] and repo["contributing_path"]:
        quoted = "/".join(urllib.parse.quote(part) for part in repo["contributing_path"].split("/"))
        contributing_url = f"{repo['html_url']}/blob/{repo['default_branch']}/{quoted}"
    title = repo["contributing_path"] if repo["has_contributing"] and repo["contributing_path"] else "No CONTRIBUTING file detected"
    open_guide = (
        f'<a class="btn btn-ghost btn-sm" href="{contributing_url}" target="_blank" rel="noreferrer noopener">Open guide ↗</a>'
        if contributing_url
        else ""
    )
    if repo["contributing_excerpt"]:
        body = f'<pre class="contributing-excerpt">{e(repo["contributing_excerpt"])}</pre>'
    elif repo["has_contributing"]:
        body = '<p class="contributing-empty">No readable text excerpt was captured from the contributing guide.</p>'
    else:
        body = '<p class="contributing-empty">No CONTRIBUTING guide was found — check the README and recent merged PRs for expectations.</p>'
    return f"""<div class="contributing-box">
  <div class="contributing-head">
    <div>
      <span class="contributing-kicker">CONTRIBUTING context</span>
      <h4 class="contributing-title">{e(title)}</h4>
    </div>
    <div class="contributing-actions">
      {open_guide}
      <button type="button" class="btn btn-secondary btn-sm">Copy context prompt</button>
    </div>
  </div>
  {body}
</div>"""


def repo_card(repo: dict, *, expanded: bool = False, interactive: bool = False) -> str:
    starter_issues = sorted(repo["starter_issues"], key=lambda item: -item["fit_score"])
    remaining = max(0, repo["open_beginner_issues_count"] - len(starter_issues))
    more_issues_url = (
        f"{repo['html_url']}/issues?q="
        + urllib.parse.quote('is:issue is:open label:"good first issue"')
    )
    lang_color = LANGUAGE_COLORS.get(repo["language"] or "", "#8b5cf6" if repo["language"] else "#8b93a7")
    topics = "".join(f'<span class="topic-tag">{e(topic)}</span>' for topic in repo["topics"][:4])
    license_html = f'<span title="License">{e(repo["license"])}</span>' if repo["license"] else ""
    commits = repo["commits_last_30d"]
    commits_label = "commits unknown" if commits is None else f"{commits} commits / 30d"
    contrib_label = (repo["contributing_path"] or "CONTRIBUTING") if repo["has_contributing"] else "No CONTRIBUTING file"
    beginner_count = repo["open_beginner_issues_count"]

    if starter_issues:
        hint = f"{'Hide' if expanded else 'Show'} top {len(starter_issues)} starter issue{'s' if len(starter_issues) != 1 else ''} + CONTRIBUTING context"
    else:
        hint = "Hide details" if expanded else "Show contributing context"

    details_html = ""
    if expanded or interactive:
        if starter_issues:
            rows = "".join(issue_row(item, bookmarked=item["issue"]["url"] in D.BOOKMARKED_URLS) for item in starter_issues)
            starter_html = f'<ul class="issue-list">{rows}</ul>'
        else:
            starter_html = ""
        more_html = ""
        if remaining > 0:
            more_html = (
                f'<div class="repo-more-link"><a href="{more_issues_url}" target="_blank" rel="noreferrer noopener">'
                f"Browse {remaining} more starter issue{'s' if remaining != 1 else ''} on GitHub ↗</a></div>"
            )
        details_html = f"""<div class="repo-details"{'' if expanded else ' hidden'}>
  {starter_html}
  {more_html}
  {contributing_box(repo)}
</div>"""

    interactive_attr = " data-repo-interactive" if interactive else ""
    badge_title = f"Repo fit score: {repo['repo_fit_score']}/100 (LLM fit + deterministic repo signals)"
    return f"""<article class="repo-card top-repo-card{' expanded' if expanded else ''}"{interactive_attr}>
  <div class="repo-summary" role="button" tabindex="0" aria-expanded="{str(expanded).lower()}" aria-label="{'Hide' if expanded else 'Show'} starter issues and contributing context for {e(repo['full_name'])}">
    <header class="repo-header">
      <div class="repo-heading">
        <div class="repo-title-row">
          <a class="repo-name" href="{repo['html_url']}" target="_blank" rel="noreferrer noopener">{REPO_SVG}<span>{e(repo['full_name'])}</span></a>
          <span class="lang-pill"><span class="lang-dot" style="background: {lang_color}"></span>{e(repo['language'])}</span>
        </div>
        <p class="repo-desc">{e(repo['description'])}</p>
        <div class="repo-meta">
          <span title="Stars">★ {compact(repo['stars'])}</span>
          <span title="Forks">⑂ {compact(repo['forks'])}</span>
          <span title="Last push">Updated {e(repo['last_pushed'])}</span>
          {license_html}
          {topics}
        </div>
      </div>
      <div class="repo-best" title="{badge_title}">
        {score_badge(repo['repo_fit_score'], 'md')}
        <span>repo fit</span>
      </div>
    </header>
    <div class="repo-body">
      <p class="repo-why">{e(repo['why_contribute'])}</p>
      <div class="repo-signals">
        <span class="signal-badge speed-{repo['maintainer_speed']}" title="Median time from PR open to merge/close across the last {repo['closed_prs_sampled']} closed PRs">⚡ {e(speed_text(repo))}</span>
        <span class="signal-badge {friendliness_class(repo['first_time_friendliness'])}" title="{repo['outside_merged_prs']} of {repo['merged_prs_sampled']} merged PRs came from outside contributors ({repo['closed_prs_sampled']} closed PRs sampled, bots excluded)">🤝 {e(friendliness_text(repo['first_time_friendliness']))}</span>
        <span class="signal-badge {activity_class(repo['commits_last_30d'])}" title="Commits pushed in the last 30 days (capped at 100)">● {commits_label}</span>
        <span class="signal-badge {backlog_class(repo['open_prs'])}" title="Open pull requests (100+ means a congested queue)">⇄ {e(open_prs_text(repo['open_prs']))}</span>
        <span class="signal-badge {'good' if repo['has_contributing'] else 'neutral'}">📄 {e(contrib_label)}</span>
        <span class="signal-badge neutral" title="Open good-first-issue and help-wanted issues">✦ {beginner_count} starter issue{'s' if beginner_count != 1 else ''}</span>
      </div>
      <div class="repo-card-foot">
        <span class="repo-expand-hint" data-repo-hint>{hint}</span>
        <button type="button" class="btn btn-ghost btn-sm repo-expand-btn" aria-expanded="{str(expanded).lower()}" data-repo-toggle>{'Hide details ▲' if expanded else 'View details ▼'}</button>
      </div>
    </div>
  </div>
  {details_html}
</article>"""


def results_html(result: dict, *, view: str = "repos", trace_open: bool = False,
                 trace_expanded: set[int] | frozenset[int] = frozenset(),
                 trace_max_height: str | None = None,
                 expanded_repos: set[str] | frozenset[str] = frozenset(),
                 interactive_repos: bool = False, issues_focus: bool = False,
                 queries_open: bool = False, include_trace: bool = True,
                 include_top_picks: bool = True, include_warnings: bool = True,
                 include_queries: bool = True, interactive_tabs: bool = True,
                 include_view_toggle: bool = True) -> str:
    profile = result["profile"]
    stats = result["stats"]
    rejections = sorted(stats["rejection_counts"].items(), key=lambda item: (-item[1], item[0]))
    total_issues = sum(len(repo_entry["issues"]) for repo_entry in result["repos"])
    has_top_repos = bool(result["top_repos"])
    legacy_fallback = view == "repos" and not has_top_repos and total_issues > 0
    active_view = "issues" if legacy_fallback else view
    repo_count = len(result["top_repos"]) or len(result["repos"])
    fallbacks = stats.get("repo_scoring_fallbacks", 0)

    niche = profile.get("niche") or ""
    niche_terms = {term.strip().lower() for term in niche.split(",") if term.strip()}
    domain_chips = [
        domain
        for domain in (profile.get("domains") or [])
        if domain.lower() != niche.lower() and domain.lower() not in niche_terms
    ]

    if total_issues > 0:
        headline = f"{repo_count} repo{'s' if repo_count != 1 else ''} worth your time · {total_issues} starter issue{'s' if total_issues != 1 else ''}"
    else:
        headline = "No matching issues this round"

    profile_bits: list[str] = []
    if profile.get("handle"):
        profile_bits.append(f'<span class="profile-chip strong">@{e(profile["handle"])}</span>')
    if niche:
        profile_bits.append(f'<span class="profile-chip niche" title="Niche / focus">◎ {e(niche)}</span>')
    for domain in domain_chips[:6]:
        profile_bits.append(
            f'<span class="profile-chip domain" title="Domain focus used for queries and scoring">{e(domain)}</span>'
        )
    for skill in profile.get("skills") or []:
        profile_bits.append(f'<span class="profile-chip">{e(skill)}</span>')
    for language, share in list((profile.get("languages") or {}).items())[:3]:
        pct = round(share * 100)
        profile_bits.append(
            f'<span class="profile-lang" title="{pct}% of recent public repo activity">{e(language)} {pct}%</span>'
        )
    profile_note = f'<p class="profile-note">{e(profile["note"])}</p>' if profile.get("note") else ""

    head_html = f"""<section class="results-head">
  <div class="results-head-main">
    <span class="eyebrow">Scan results · {e(result.get('created_ago', 'just now'))}</span>
    <h2>{e(headline)}</h2>
    <div class="profile-strip">
      {"".join(profile_bits)}
    </div>
    {profile_note}
  </div>
</section>"""

    warnings_html = ""
    if include_warnings and result.get("warnings"):
        warnings = result["warnings"]
        items = "".join(f"<li>{e(warning)}</li>" for warning in warnings)
        warnings_html = (
            f'<details class="warnings"><summary>{len(warnings)} warning{"s" if len(warnings) != 1 else ""} during this scan</summary>'
            f"<ul>{items}</ul></details>"
        )

    fallback_note = ""
    if fallbacks > 0:
        fallback_note = f" · {fallbacks} heuristic fallback{'s' if fallbacks != 1 else ''}"
    stats_html = f"""<section class="stats-grid" aria-label="Scan statistics">
  <div class="stat-card"><span class="stat-value">{stats['repos_scored']}</span><span class="stat-label">repos AI-scored{fallback_note}</span></div>
  <div class="stat-card"><span class="stat-value">{stats['issues_scored']}</span><span class="stat-label">issues AI-scored</span></div>
  <div class="stat-card"><span class="stat-value">{stats['issues_passed_filters']}</span><span class="stat-label">passed health checks</span></div>
  <div class="stat-card"><span class="stat-value">{stats['issues_checked']}</span><span class="stat-label">checked after discover</span></div>
  <div class="stat-card"><span class="stat-value">{stats['llm_calls']}</span><span class="stat-label">LLM calls · {stats['duration_seconds']:.1f}s</span></div>
</section>"""

    rejection_html = ""
    if rejections:
        chips = "".join(
            f'<span class="rejection-chip" title="{e(code)}">{e(D.REASON_LABELS.get(code, code.replace("_", " ")))} <strong>{count}</strong></span>'
            for code, count in rejections
        )
        rejection_html = f'<div class="rejection-row"><span class="rejection-label">Filtered out before scoring:</span>{chips}</div>'

    queries_html = ""
    github_queries = result.get("github_queries") or []
    web_queries = result.get("web_queries") or []
    if include_queries and (github_queries or web_queries):
        web_part = f", {len(web_queries)} web queries" if web_queries else ""
        blocks = []
        if github_queries:
            rows = []
            for query in github_queries:
                search_url = f"https://github.com/search?q={urllib.parse.quote(query)}&type=issues"
                rows.append(
                    f'<li><code>{e(query)}</code><a href="{search_url}" target="_blank" rel="noreferrer noopener">open ↗</a></li>'
                )
            blocks.append(
                f'<div><span class="queries-title">GitHub issue search</span><ul>{"".join(rows)}</ul></div>'
            )
        if web_queries:
            rows = "".join(f"<li><code>{e(query)}</code></li>" for query in web_queries)
            blocks.append(f'<div><span class="queries-title">Web discovery</span><ul>{rows}</ul></div>')
        queries_html = (
            f'<details class="queries"{" open" if queries_open else ""}>'
            f"<summary>Search strategy used ({len(github_queries)} GitHub queries{web_part})</summary>"
            f'<div class="queries-body">{"".join(blocks)}</div></details>'
        )

    trace_html = ""
    if include_trace and result.get("trace"):
        trace_html = trace_viewer(
            result["trace"],
            live=False,
            open=trace_open,
            expanded=trace_expanded,
            list_max_height=trace_max_height,
        )

    top_picks_html = ""
    if include_top_picks and result.get("top_picks"):
        cards = []
        for index, ranked in enumerate(result["top_picks"]):
            issue = ranked["issue"]
            saved = issue["url"] in D.BOOKMARKED_URLS
            skills = "".join(f'<span class="pill pill-skill">{e(skill)}</span>' for skill in ranked["skills_needed"][:3])
            label = "View game plan" if ranked.get("game_plan") else "View details"
            cards.append(f"""<article class="pick-card pick-{index + 1}">
  <div class="pick-top">
    <span class="pick-rank">#{index + 1}</span>
    {score_badge(ranked['fit_score'], 'lg')}
  </div>
  <a class="pick-title" href="{issue['url']}" target="_blank" rel="noreferrer noopener">{e(issue['title'])}</a>
  <div class="pick-repo">{e(ranked['repo']['full_name'])}<span>· #{issue['number']}</span><span>· ★ {compact(ranked['repo']['stars'])}</span></div>
  <p class="pick-summary">{e(ranked['summary'])}</p>
  <div class="pick-tags"><span class="pill pill-effort">⏱ {e(ranked['estimated_effort'])}</span>{skills}</div>
  <div class="pick-actions">
    <button type="button" class="btn btn-primary btn-sm">{label}</button>
    {bookmark_button(saved)}
  </div>
</article>""")
        top_picks_html = f"""<section class="top-picks">
  <div class="section-heading">
    <h2><span class="section-kicker">Top picks</span> Start here</h2>
    <p>Each top pick includes a focused PR game plan built from the repository tree, README, and CONTRIBUTING guide.</p>
  </div>
  <div class="top-picks-grid">
    {newline_join(*cards)}
  </div>
</section>"""

    view_toggle_html = ""
    if include_view_toggle and (has_top_repos or total_issues > 0):
        repos_selected = active_view == "repos"
        repos_disabled = " disabled" if not has_top_repos else ""
        repos_title = "Repo-first recommendations" if has_top_repos else "This scan has no repo-level rankings"
        tab_attrs = ""
        if interactive_tabs and not legacy_fallback:
            repos_attr = ' data-ref-screen="results-repos"'
            issues_attr = ' data-ref-screen="results-issues"'
        else:
            repos_attr = issues_attr = ""
        view_toggle_html = f"""<div class="view-toggle" role="tablist" aria-label="Result view">
  <button type="button" role="tab" aria-selected="{str(repos_selected).lower()}" class="view-tab{' active' if repos_selected else ''}"{repos_disabled} title="{repos_title}"{repos_attr}>Best Repos <span>{len(result['top_repos'])}</span></button>
  <button type="button" role="tab" aria-selected="{str(not repos_selected).lower()}" class="view-tab{'' if repos_selected else ' active'}"{issues_attr}>All Issues <span>{total_issues}</span></button>
</div>"""

    legacy_html = ""
    if legacy_fallback:
        legacy_html = (
            '<div class="legacy-notice">This scan has no repo-level rankings (it was probably created before Best Repos existed). '
            "Showing all issues instead.</div>"
        )

    body_html = ""
    if active_view == "repos":
        if has_top_repos:
            cards = "".join(
                repo_card(
                    repo,
                    expanded=repo["full_name"] in expanded_repos,
                    interactive=interactive_repos,
                )
                for repo in result["top_repos"]
            )
            body_html = f"""<section class="repo-section best-repos-section">
  <div class="section-heading">
    <h2><span class="section-kicker">Best repos</span> Contribute where PRs get merged</h2>
    <p>Repo fit blends your stack with real maintainer signals: review speed, how often outside contributors get merged, recent activity, PR queue size, and setup docs. Click any repo to see starter issues and its CONTRIBUTING context.</p>
  </div>
  <div class="repo-list">{cards}</div>
</section>"""
        else:
            body_html = """<section class="empty-state">
  <div class="empty-icon">◇</div>
  <h3>Nothing survived the health filters</h3>
  <p>Try a different mix of skills (rubrics differ per stack), widen the star range, or check the spelling of the GitHub handle. Repos with 100+ open PRs, no recent pushes, or missing setup docs are dropped automatically.</p>
</section>"""
    else:
        all_issues = sorted(
            [ranked for repo_entry in result["repos"] for ranked in repo_entry["issues"]],
            key=lambda ranked: -ranked["fit_score"],
        )
        rows = "".join(
            issue_row(ranked, show_repo_line=True, bookmarked=ranked["issue"]["url"] in D.BOOKMARKED_URLS)
            for ranked in all_issues
        )
        body_html = f"""<section class="repo-section">
  <div class="section-heading">
    <h2><span class="section-kicker">All issues</span> Every surviving starter issue</h2>
    <p>A flat list of every issue that passed the deterministic health checks, ordered by fit score. Switch to Best Repos for repo-level odds.</p>
  </div>
  <article class="repo-card">
    <ul class="issue-list">{rows}</ul>
  </article>
</section>"""

    return f"""<div class="results">
{head_html}
{warnings_html}
{stats_html}
{rejection_html}
{"" if issues_focus else queries_html}
{"" if issues_focus else trace_html}
{"" if issues_focus else top_picks_html}
{view_toggle_html}
{legacy_html}
{body_html}
</div>"""


# ---------------------------------------------------------------------------
# Issue detail modal
# ---------------------------------------------------------------------------

EXTERNAL_SVG = (
    '<svg viewBox="0 0 20 20" width="14" height="14" aria-hidden="true">'
    '<path d="M7 4h9v9M16 4 6 14" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" /></svg>'
)


def issue_modal(ranked: dict, *, bookmarked: bool, background: str, uid: str) -> str:
    issue = ranked["issue"]
    repo = ranked["repo"]
    plan = ranked.get("game_plan")
    meta_pills = [f'<span class="pill pill-effort">⏱ {e(ranked["estimated_effort"])}</span>']
    meta_pills += [f'<span class="pill pill-skill">{e(skill)}</span>' for skill in ranked["skills_needed"]]
    meta_pills += [f'<span class="pill pill-label">{e(label)}</span>' for label in ranked["labels"][:4]]

    facts = []
    if ranked["author"]:
        facts.append(f'<span>Opened by @{e(ranked["author"])}</span>')
    if ranked["created"]:
        facts.append(f'<span>{e(ranked["created"])}</span>')
    facts.append(f'<span>{ranked["comments"]} comments</span>')
    if ranked["updated_date"]:
        facts.append(f'<span>updated {e(ranked["updated_date"])}</span>')
    facts.append(f'<span>★ {repo["stars"]}</span>')

    red_flags_html = ""
    if ranked["red_flags"]:
        items = "".join(f"<li>{e(flag)}</li>" for flag in ranked["red_flags"])
        red_flags_html = f"""<section class="modal-section">
  <h3>Things to watch</h3>
  <ul class="red-flag-list">{items}</ul>
</section>"""

    if plan:
        files = "".join(f'<code class="file-chip">{e(file)}</code>' for file in plan["files_to_read"])
        files_html = ""
        if plan["files_to_read"]:
            files_html = f'<div class="files-to-read"><span class="files-label">Read first</span><div class="file-chips">{files}</div></div>'
        plan_html = f'{files_html}<div class="markdown">{render_markdown(plan["steps_markdown"])}</div>'
        plan_title = "Your PR game plan"
    else:
        plan_html = (
            '<div class="info-box">Game plans are generated for the top 3 matches of each scan. This issue scored well but ranked outside '
            "that group — bookmark it and explore it with the context prompt below, or re-run the scan with a narrower skill set.</div>"
        )
        plan_title = "PR game plan"

    health_html = ""
    health = ranked.get("health")
    if health and health.get("rules"):
        items = []
        for rule in health["rules"]:
            passed = rule["passed"]
            items.append(
                f'<div class="health-item {"ok" if passed else "fail"}" title="{e(rule["detail"])}">'
                f'<span class="health-icon">{"✓" if passed else "✕"}</span>'
                f'<span><strong>{e(D.RULE_LABELS.get(rule["rule"], rule["rule"]))}</strong><small>{e(rule["detail"])}</small></span></div>'
            )
        health_html = f"""<section class="modal-section">
  <h3>Deterministic health checks</h3>
  <div class="health-grid">
    {"".join(items)}
  </div>
</section>"""

    body_html = ""
    if issue["body"].strip():
        body_html = (
            f'<details class="issue-body-details"><summary>Original issue description</summary>'
            f'<pre class="issue-body-text">{e(issue["body"])}</pre></details>'
        )

    return f"""<div class="modal-backdrop" role="presentation" data-ref-close="{background}">
  <div class="modal" role="dialog" aria-modal="true" aria-labelledby="issue-modal-title-{uid}">
    <header class="modal-header">
      <div class="modal-repo">
        <a href="{repo['html_url']}" target="_blank" rel="noreferrer noopener" class="repo-name">{e(repo['full_name'])}</a>
        <span class="issue-number">#{issue['number']}</span>
      </div>
      <button type="button" class="modal-close" data-ref-close="{background}" aria-label="Close details">{CLOSE_SVG}</button>
    </header>

    <div class="modal-body">
      <a id="issue-modal-title-{uid}" class="modal-title" href="{issue['url']}" target="_blank" rel="noreferrer noopener">{e(issue['title'])}</a>

      <div class="modal-meta">
        {score_badge(ranked['fit_score'], 'lg')}
        <div class="modal-meta-items">{"".join(meta_pills)}</div>
      </div>

      <div class="modal-facts">{"".join(facts)}</div>

      <section class="modal-section">
        <h3>Why this fits you</h3>
        <p class="modal-summary">{e(ranked['summary'])}</p>
      </section>

      {red_flags_html}

      <section class="modal-section">
        <h3>{plan_title}</h3>
        {plan_html}
      </section>

      {health_html}

      {body_html}
    </div>

    <footer class="modal-footer">
      <a class="btn btn-primary" href="{issue['url']}" target="_blank" rel="noreferrer noopener">Open on GitHub {EXTERNAL_SVG}</a>
      <button type="button" class="btn btn-secondary">Copy AI context prompt</button>
      {bookmark_button(bookmarked, with_label=True, extra_class="btn btn-ghost bookmark-modal-btn")}
    </footer>
  </div>
</div>"""


# ---------------------------------------------------------------------------
# Settings modal
# ---------------------------------------------------------------------------

def password_input(field_id: str, placeholder: str) -> str:
    return (
        f'<div class="password-wrap"><input id="{field_id}" class="text-input" type="password" value="" '
        f'placeholder="{e(placeholder)}" autocomplete="off" autocapitalize="none" spellcheck="false">'
        f'<button type="button" class="password-toggle" aria-label="Show value" aria-pressed="false">Show</button></div>'
    )


def secret_meta(state: dict) -> str:
    return (
        '<span class="secret-status"><span class="secret-chip is-set" title="Saved value — only the last 4 characters are ever shown">'
        f'Saved ••••{e(state["last4"])}</span><button type="button" class="secret-clear-btn">Clear</button></span>'
    )


def settings_modal(*, background: str, uid: str) -> str:
    s = D.SETTINGS
    keep = "Leave blank to keep the saved value"
    presets = [
        ("groq", "Groq"),
        ("gemini", "Gemini"),
        ("ollama", "Local Ollama"),
        ("custom", "Custom / Tunneled URL"),
    ]
    preset_buttons = "".join(
        f'<button type="button" class="preset-btn{" active" if pid == "groq" else ""}" aria-pressed="{str(pid == "groq").lower()}">{label}</button>'
        for pid, label in presets
    )
    return f"""<div class="modal-backdrop" role="presentation" data-ref-close="{background}">
  <div class="modal settings-modal" role="dialog" aria-modal="true" aria-labelledby="settings-modal-title-{uid}" tabindex="-1">
    <header class="modal-header">
      <div class="settings-title-wrap">
        <span class="eyebrow">Runtime configuration</span>
        <h2 id="settings-modal-title-{uid}" class="settings-title">Settings</h2>
      </div>
      <button type="button" class="modal-close" data-ref-close="{background}" aria-label="Close settings">{CLOSE_SVG}</button>
    </header>

    <form class="settings-form" onsubmit="return false">
      <div class="modal-body settings-body">
        <section class="settings-section">
          <div class="settings-section-head">
            <h3>GitHub</h3>
            <p>Used for issue search, health checks, and reading README / CONTRIBUTING files.</p>
          </div>
          <div class="field">
            <div class="settings-label-row">
              <label class="field-label" for="settings-github-token-{uid}"><code class="env-name">GITHUB_TOKEN</code></label>
              {secret_meta(s['github_token'])}
            </div>
            {password_input(f"settings-github-token-{uid}", keep)}
            <p class="settings-hint">Strongly recommended. Without a token GitHub limits search to ~10 requests/min and 60 requests/hour; a read-only fine-grained or classic PAT with public access is enough.</p>
          </div>
        </section>

        <section class="settings-section">
          <div class="settings-section-head">
            <h3>LLM connection</h3>
            <p>One OpenAI-compatible client — cloud API, local runtime, or a tunneled GPU model. Only these three values change.</p>
          </div>

          <div class="preset-row" role="group" aria-label="LLM connection presets">{preset_buttons}</div>
          <p class="settings-hint">Cloud API. Create an API key at console.groq.com — fast hosted open models.</p>

          <div class="field">
            <label class="field-label" for="settings-llm-base-url-{uid}"><code class="env-name">LLM_BASE_URL</code></label>
            <input id="settings-llm-base-url-{uid}" class="text-input" type="text" inputmode="url" value="{e(s['llm_base_url'])}" placeholder="http://localhost:11434/v1" autocomplete="off" autocapitalize="none" spellcheck="false">
          </div>

          <div class="field">
            <div class="settings-label-row">
              <label class="field-label" for="settings-llm-api-key-{uid}"><code class="env-name">LLM_API_KEY</code></label>
              {secret_meta(s['llm_api_key'])}
            </div>
            {password_input(f"settings-llm-api-key-{uid}", keep)}
            <p class="settings-hint">Cloud APIs need their key here. Local servers that don't check auth accept any placeholder such as ollama.</p>
          </div>

          <div class="field">
            <label class="field-label" for="settings-llm-model-{uid}"><code class="env-name">LLM_MODEL</code></label>
            <input id="settings-llm-model-{uid}" class="text-input" type="text" value="{e(s['llm_model'])}" placeholder="qwen2.5:7b" autocomplete="off" autocapitalize="none" spellcheck="false">
          </div>

          <div class="llm-test-row">
            <button type="button" class="btn btn-secondary">Test LLM Connection</button>
            <span class="settings-hint">Tests the values above without saving them.</span>
          </div>

          <div class="test-result ok" role="status" aria-live="polite">
            <span aria-hidden="true">✓</span>
            <span><strong>Connected</strong> in 412 ms · model <code>{e(s['llm_model'])}</code> · JSON mode works</span>
          </div>
        </section>

        <section class="settings-section">
          <div class="settings-section-head">
            <h3>Optional integrations</h3>
            <p>Leave these blank to keep the defaults: no web discovery and in-memory storage.</p>
          </div>

          <div class="field">
            <div class="settings-label-row">
              <label class="field-label" for="settings-tavily-key-{uid}"><code class="env-name">TAVILY_API_KEY</code></label>
              {secret_meta(s['tavily_api_key'])}
            </div>
            {password_input(f"settings-tavily-key-{uid}", keep)}
            <p class="settings-hint">Enables the web-discovery stage that surfaces newer, underrated repositories.</p>
          </div>

          <div class="field">
            <label class="field-label" for="settings-supabase-url-{uid}"><code class="env-name">SUPABASE_URL</code></label>
            <input id="settings-supabase-url-{uid}" class="text-input" type="text" inputmode="url" value="{e(s['supabase_url'])}" placeholder="https://your-project.supabase.co" autocomplete="off" autocapitalize="none" spellcheck="false">
          </div>

          <div class="field">
            <div class="settings-label-row">
              <label class="field-label" for="settings-supabase-key-{uid}"><code class="env-name">SUPABASE_SERVICE_ROLE_KEY</code></label>
              {secret_meta(s['supabase_service_role_key'])}
            </div>
            {password_input(f"settings-supabase-key-{uid}", keep)}
            <p class="settings-hint">Run <code>supabase/schema.sql</code> first. The service-role key stays server-side and enables the repo cache, bookmarks, and scan history in Supabase.</p>
          </div>
        </section>
      </div>

      <footer class="modal-footer settings-footer">
        <p class="settings-save-note">Writes to <code title="scopeos/.env">.env</code> and applies immediately — no restart needed.</p>
        <div class="settings-save-actions">
          <button type="button" class="btn btn-ghost" data-ref-close="{background}">Cancel</button>
          <button type="submit" class="btn btn-primary">Save settings</button>
        </div>
      </footer>
    </form>
  </div>
</div>"""


def modal_stage(background_app_html: str, overlay_html: str) -> str:
    return (
        '<div class="ref-modal-stage">'
        f'<div class="ref-modal-bg" aria-hidden="true">{background_app_html}</div>'
        f"{overlay_html}"
        "</div>"
    )


# ---------------------------------------------------------------------------
# Saved + History views
# ---------------------------------------------------------------------------

def saved_view(*, empty: bool = False) -> str:
    heading = """<div class="section-heading">
  <h2><span class="section-kicker">Bookmarks</span> Saved issues</h2>
  <p>Your shortlist — kept per browser so you can come back and pick up where you left off.</p>
</div>"""
    if empty:
        return f"""<section class="saved-view">
  {heading}
  <div class="empty-state">
    <div class="empty-icon">☆</div>
    <h3>No saved issues yet</h3>
    <p>Run a scan and tap the bookmark icon on any issue worth coming back to.</p>
    <button type="button" class="btn btn-primary">Start a scan</button>
  </div>
</section>"""
    cards = []
    for bookmark in D.BOOKMARKS:
        ranked = ranked_issue(bookmark["key"])
        issue = ranked["issue"]
        repo = ranked["repo"]
        skills = "".join(f'<span class="pill pill-skill">{e(skill)}</span>' for skill in ranked["skills_needed"][:4])
        plan_pill = '<span class="pill pill-plan">✦ game plan ready</span>' if ranked.get("game_plan") else ""
        label = "Game plan" if ranked.get("game_plan") else "Details"
        cards.append(f"""<article class="saved-card">
  {score_badge(ranked['fit_score'], 'md')}
  <div class="saved-main">
    <a class="issue-title" href="{issue['url']}" target="_blank" rel="noreferrer noopener">{e(issue['title'])} <span class="issue-number">#{issue['number']}</span></a>
    <div class="saved-repo">{e(repo['full_name'])} · ★ {repo['stars']} · saved {e(bookmark['saved'])}</div>
    <p class="issue-summary">{e(ranked['summary'])}</p>
    <div class="issue-tags"><span class="pill pill-effort">⏱ {e(ranked['estimated_effort'])}</span>{skills}{plan_pill}</div>
  </div>
  <div class="issue-actions">
    <button type="button" class="btn btn-ghost btn-sm">{label}</button>
    {bookmark_button(True)}
  </div>
</article>""")
    return f"""<section class="saved-view">
  {heading}
  <div class="saved-list">
    {newline_join(*cards)}
  </div>
</section>"""


def history_view(*, empty: bool = False, saved_target: str = "saved") -> str:
    heading = """<div class="section-heading">
  <h2><span class="section-kicker">Past runs</span> Scan history</h2>
  <p>Every completed scan is stored with its full ranked result so you can reopen it later.</p>
</div>"""
    if empty:
        return f"""<section class="history-view">
  {heading}
  <div class="empty-state">
    <div class="empty-icon">◷</div>
    <h3>No scans yet</h3>
    <p>Your scan history will appear here after your first run.</p>
    <button type="button" class="btn btn-primary">Run your first scan</button>
  </div>
</section>"""
    rows = []
    for item in D.HISTORY:
        title_bits = []
        if item["handle"]:
            title_bits.append(f'<span class="profile-chip strong">@{e(item["handle"])}</span>')
        for skill in item["skills"][:4]:
            title_bits.append(f'<span class="profile-chip">{e(skill)}</span>')
        if len(item["skills"]) > 4:
            title_bits.append(f'<span class="profile-chip">+{len(item["skills"]) - 4}</span>')
        rows.append(f"""<article class="history-row">
  <div class="history-score">
    <span class="history-score-value">{item['top_score']}</span>
    <span class="history-score-label">top score</span>
  </div>
  <div class="history-main">
    <div class="history-title-row">{"".join(title_bits)}</div>
    <div class="history-meta">
      <span>{e(item['created'])}</span>
      <span>{item['issue_count']} issues · {item['repo_count']} repos</span>
      <span>{item['duration_seconds']:.1f}s</span>
      <span class="history-status status-{item['status']}">{item['status']}</span>
    </div>
  </div>
  <button type="button" class="btn btn-secondary btn-sm">Open results</button>
</article>""")
    return f"""<section class="history-view">
  {heading}
  <div class="history-list">
    {newline_join(*rows)}
  </div>
</section>"""


# ---------------------------------------------------------------------------
# Screen payloads
# ---------------------------------------------------------------------------

ERR_MSG = "LLM scoring failed for acme/termdeck#142: LLM request failed after 3 attempts: connection timed out (30s read timeout)"

RUNNING_EVENTS = [
    {"type": "stage_started", "stage": "profile", "message": "Building profile for @octocat with niche “CLI tools, Self-hosted”…"},
    {"type": "stage_progress", "stage": "profile", "message": "Inferred 4 domain areas and 18 public repositories."},
    {"type": "stage_started", "stage": "discovery", "message": "Planning repo-first queries (topics: cli, self-hosted, devtools)…"},
    {"type": "stage_progress", "stage": "discovery", "message": "Found 11 candidate repositories across GitHub and web search."},
    {"type": "stage_started", "stage": "filtering", "message": "Running deterministic health checks on 31 candidate issues…"},
    {"type": "stage_progress", "stage": "filtering", "message": "12 issue(s) passed health checks; 19 filtered out."},
    {"type": "stage_started", "stage": "repo_scoring", "message": "Scoring 9 repo(s) for fit, approachability, and PR acceptance odds…"},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "91/100 · acme/termdeck — fast-moving Python TUI with responsive reviews and real starter issues.", "data": {"repo_fit_score": 91}},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "84/100 · acme/flagctl — small, well-tested Rust CLI with an empty PR queue.", "data": {"repo_fit_score": 84}},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "78/100 · kestrel-labs/pulseboard — strong observability match; slower reviews and no CONTRIBUTING.", "data": {"repo_fit_score": 78}},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "72/100 · forgebuild/smithy — solid DevTools fit; contributor docs are thin.", "data": {"repo_fit_score": 72}},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "69/100 · mosaic-io/trailwatch — useful log tooling; few beginner issues.", "data": {"repo_fit_score": 69}},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "66/100 · tinyforge/lintpack — tidy Python linter; small community.", "data": {"repo_fit_score": 66}},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "61/100 · northstar-dev/stacklite — good self-hosted fit; Go is outside your main stack.", "data": {"repo_fit_score": 61}},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "58/100 · quietloop/envsync — heuristic estimate (repo score LLM call failed).", "data": {"repo_fit_score": 58}},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "55/100 · lantern-oss/reqlog — early-stage FastAPI logging middleware.", "data": {"repo_fit_score": 55}},
    {"type": "stage_started", "stage": "scoring", "message": "Scoring 12 issues one by one with llama-3.3-70b-versatile…"},
    {"type": "issue_scored", "stage": "scoring", "message": "92/100 · acme/termdeck#142 — Add a compact mode for narrow terminals", "data": {"fit_score": 92}},
    {"type": "issue_scored", "stage": "scoring", "message": "86/100 · acme/flagctl#88 — Add JSON output to flagctl eval", "data": {"fit_score": 86}},
]

ERROR_EVENTS = [
    {"type": "stage_started", "stage": "profile", "message": "Building profile for @octocat with niche “CLI tools, Self-hosted”…"},
    {"type": "stage_progress", "stage": "profile", "message": "Inferred 4 domain areas and 18 public repositories."},
    {"type": "stage_started", "stage": "discovery", "message": "Planning repo-first queries (topics: cli, self-hosted, devtools)…"},
    {"type": "stage_progress", "stage": "discovery", "message": "Found 11 candidate repositories across GitHub and web search."},
    {"type": "stage_progress", "stage": "filtering", "message": "12 issue(s) passed health checks; 19 filtered out."},
    {"type": "stage_started", "stage": "repo_scoring", "message": "Scoring 9 repo(s) for fit, approachability, and PR acceptance odds…"},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "91/100 · acme/termdeck — fast-moving Python TUI with responsive reviews and real starter issues.", "data": {"repo_fit_score": 91}},
    {"type": "repo_scored", "stage": "repo_scoring", "message": "84/100 · acme/flagctl — small, well-tested Rust CLI with an empty PR queue.", "data": {"repo_fit_score": 84}},
    {"type": "stage_started", "stage": "scoring", "message": "Scoring 12 issues one by one with llama-3.3-70b-versatile…"},
    {"type": "error", "stage": "scoring", "message": ERR_MSG},
]


def results_lite_bg(uid: str) -> str:
    lite_result = sample_result()
    lite_results = results_html(
        lite_result,
        view="repos",
        include_trace=False,
        include_top_picks=False,
        include_queries=False,
        include_warnings=False,
        expanded_repos=set(),
        interactive_repos=False,
        interactive_tabs=False,
    )
    return app(
        "scan",
        hero(True, search_form(D.FORM_FILLED, uid)) + lite_results,
        scan_target="results-repos",
    )


def settings_bg(uid: str) -> str:
    return app(
        "scan",
        hero(False, search_form(D.FORM_FILLED, uid)) + how_it_works(),
        scan_target="home",
    )


def build_screen_payloads() -> list[dict]:
    screens: list[dict] = []

    def add(group: str, screen_id: str, title: str, desc: str, fragment: str, *, no_frame: bool = False):
        screens.append({
            "group": group,
            "id": screen_id,
            "title": title,
            "desc": desc,
            "fragment": fragment,
        })

    # --- Scan ---------------------------------------------------------------
    add(
        "Scan", "home", "Landing — search form + pipeline explainer",
        "The entry screen. The search form is shown filled: handle, selected skills, two active niche quick tags merged into the free-text niche field "
        "(both stay in sync in the live app), star range, and the low-value-task opt-in. The hero copy and the four-step pipeline explainer sit below and above it.",
        app("scan", hero(False, search_form(D.FORM_FILLED, "home")) + how_it_works(), scan_target="home"),
    )

    add(
        "Scan", "running", "Running scan — progress + live AI trace",
        "Mid-scan snapshot while issues are being scored (75%). Finished stages are checked, the current stage is highlighted, and the CTA reads “Scanning…”. "
        "The AI trace viewer is normally collapsed; it is opened here, marked live, and scrolled to the newest call with Prompt Sent and Raw Response Received "
        "visible — the raw response keeps its think block, which the parser strips before reading JSON. Two earlier fallback errors are counted in the toggle.",
        app(
            "scan",
            hero(True, search_form(D.FORM_FILLED, "running", busy=True))
            + progress_panel(
                RUNNING_EVENTS, "running",
                traces=ALL_TRACES[:12], trace_open=True, trace_expanded={11}, trace_max_height="none",
            ),
            scan_target="running",
        ),
    )

    add(
        "Scan", "scan-error", "Scan failed — error state + failed AI call",
        "The pipeline stopped during issue scoring. The current stage turns red, the progress bar switches to danger, the panel shows the failure message, and "
        "the trace viewer displays 1 error with its call expanded: error text, the prompt that was sent, and the empty-response placeholder for the raw response. "
        "The form is editable again so the scan can be retried.",
        app(
            "scan",
            hero(True, search_form(D.FORM_FILLED, "scan-error", busy=False))
            + progress_panel(
                ERROR_EVENTS, "error", error=ERR_MSG,
                traces=[ALL_TRACES[0], ALL_TRACES[1], scan_error_trace()],
                trace_open=True, trace_expanded={2}, trace_max_height="none",
            ),
            scan_target="scan-error",
        ),
    )

    empty_form = search_form(
        D.FORM_EMPTY, "form-error",
        error="Enter a GitHub handle, pick at least one skill, or describe your niche/focus.",
    )
    feedback_app = app(
        "scan",
        hero(True, empty_form),
        scan_target="home",
        extra_after='<div class="toast" role="status">Saved — find it in the Saved tab.</div>',
    )
    add(
        "Scan", "form-error", "Search form — empty + validation error + toast",
        "Compact hero with an empty form and the local validation banner shown when no handle, skills, or niche are provided. The frame is clipped just below "
        "the submit button; the toast in the bottom-right corner illustrates bookmark feedback.",
        f'<div class="ref-viewport-stage">{feedback_app}</div>',
    )

    # --- Results ------------------------------------------------------------
    full_result = sample_result()
    full_result["trace"] = ALL_TRACES
    add(
        "Results", "results-repos", "Results — Best Repos (default view)",
        "Completed scan. In order: niche/domain profile strip, collapsible warnings, five stat cards, rejection reasons, the search strategy (opened here for "
        "reference), AI trace (also opened here; default is collapsed — list scrolls through all 26 calls), Top picks, the Best Repos / All Issues toggle, and the "
        "repo list. The first repo is expanded to show starter issues, the “browse more” link, and CONTRIBUTING context; click any card header to toggle it.",
        app(
            "scan",
            hero(True, search_form(D.FORM_FILLED, "results-repos"))
            + results_html(
                full_result, view="repos", trace_open=True, expanded_repos={"acme/termdeck"},
                interactive_repos=True, queries_open=True, interactive_tabs=True,
            ),
            scan_target="results-repos",
        ),
    )

    issues_result = sample_result()
    issues_result["trace"] = ALL_TRACES
    add(
        "Results", "results-issues", "Results — All Issues view",
        "The same scan switched to All Issues: every surviving starter issue in one flat list, ordered by fit score, with effort, skills, red flags, comments, "
        "updated time, and bookmark controls. In the live app the profile header, stats, search strategy, AI trace, and Top picks repeat above the toggle; "
        "they are omitted on this screen so the reference stays focused.",
        app(
            "scan",
            hero(True, search_form(D.FORM_FILLED, "results-issues"))
            + results_html(issues_result, view="issues", issues_focus=True, interactive_tabs=True),
            scan_target="results-issues",
        ),
    )

    empty = empty_result()
    add(
        "Results", "results-empty", "Results — nothing survived the filters",
        "An empty scan: the headline reads “No matching issues this round”, stats show zero survivors, and the rejection breakdown explains why. The empty "
        "state replaces Top picks, the view toggle, and repo cards; no AI trace is rendered when there are no recorded calls.",
        app(
            "scan",
            hero(True, search_form(D.FORM_FILLED, "results-empty"))
            + results_html(empty, view="repos", interactive_tabs=False),
            scan_target="results-empty",
        ),
    )

    legacy = legacy_result()
    add(
        "Results", "results-legacy", "Results — legacy scan fallback",
        "A stored scan created before repo-level rankings existed (no top_repos, no top_picks, no niche/domains, no trace). Best Repos is disabled, the legacy "
        "notice is shown, and every issue renders in the flat list so old history entries stay usable.",
        app(
            "scan",
            hero(True, search_form(D.FORM_FILLED, "results-legacy"))
            + results_html(legacy, view="repos", interactive_repos=False, interactive_tabs=False, queries_open=False),
            scan_target="results-legacy",
        ),
    )

    # --- Overlays -----------------------------------------------------------
    add(
        "Overlays", "issue-modal", "Issue detail — top pick with game plan",
        "Issue dialog for top pick #142 (saved): repo + issue header, title, score and effort/skill/label pills, facts, “Why this fits you”, “Things to watch”, "
        "read-first file chips, the rendered markdown game plan (headings, ordered steps, code block, verification commands), the six deterministic health "
        "checks, the collapsed original description, and footer actions. Scroll inside the frame to reach the bottom of the dialog.",
        modal_stage(
            results_lite_bg("bg-issue-modal"),
            issue_modal(ranked_issue("termdeck#142"), bookmarked=True, background="results-repos", uid="issue-modal"),
        ),
    )

    add(
        "Overlays", "issue-modal-simple", "Issue detail — non-top-pick, no game plan",
        "Issue dialog for an issue outside the top 3: the info box explains why no game plan exists and points to the context prompt or a narrower re-scan. It has "
        "no red flags and no fetched health grid in this example, and the footer bookmark button is in its inactive “Save” state.",
        modal_stage(
            results_lite_bg("bg-issue-simple"),
            issue_modal(ranked_issue("termdeck#163"), bookmarked=False, background="results-repos", uid="issue-simple"),
        ),
    )

    add(
        "Overlays", "settings", "Settings dialog — loaded with successful test",
        "Runtime configuration: saved-secret chips (with last 4 characters and Clear), four LLM presets with Groq selected, editable base URL / model fields, a "
        "successful “Test LLM Connection” result (latency, model, JSON mode), optional Tavily + Supabase fields, and the sticky save footer. The backdrop and the "
        "dialog scroll inside the frame; tall content continues below the fold.",
        modal_stage(settings_bg("bg-settings"), settings_modal(background="home", uid="settings")),
    )

    # --- Library ------------------------------------------------------------
    add(
        "Library", "saved", "Saved issues — populated",
        "The Saved tab with three bookmarked issues (all with game plans ready). Each card shows score, repo/stars/saved time, fit summary, effort, skills, and "
        "the Game plan + remove-bookmark actions. The header Saved badge shows 3.",
        app("saved", saved_view(), scan_target="home"),
    )

    add(
        "Library", "saved-empty", "Saved issues — empty state",
        "The Saved tab before any bookmarks exist, with a single CTA back to the Scan tab.",
        app("saved", saved_view(empty=True), scan_target="home", saved_count=0),
    )

    add(
        "Library", "history", "Scan history — populated",
        "The History tab with four stored scans (newest first), including one failed run. Each row shows the top score, handle/skill chips, date, issue and repo "
        "counts, duration, status, and an “Open results” action that reloads the stored result.",
        app("history", history_view(), scan_target="home"),
    )

    add(
        "Library", "history-empty", "Scan history — empty state",
        "The History tab before any scans have run, with a CTA to start the first scan.",
        app("history", history_view(empty=True), scan_target="home", history_count=0),
    )

    return screens


# ---------------------------------------------------------------------------
# Reference shell (toolbar, sidebar, stage) + static-page glue
# ---------------------------------------------------------------------------

NAV_LABELS = {
    "home": "Landing + search form",
    "running": "Running scan — live trace",
    "scan-error": "Scan failed — error state",
    "form-error": "Form validation + toast",
    "results-repos": "Results — Best Repos",
    "results-issues": "Results — All Issues",
    "results-empty": "Results — empty",
    "results-legacy": "Results — legacy scan",
    "issue-modal": "Issue modal — game plan",
    "issue-modal-simple": "Issue modal — no plan",
    "settings": "Settings dialog",
    "saved": "Saved issues",
    "saved-empty": "Saved — empty",
    "history": "Scan history",
    "history-empty": "History — empty",
}

SHELL_HEAD_OPEN = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="description" content="Static UI reference for ScopeOS — every screen and state, with fictional sample data. No backend or network required.">
"""

SHELL_CSS = """
/* ---- Reference shell (everything below is reference-only, not app CSS) ---- */
[hidden] { display: none !important; }
html { height: 100%; }
body.ref-body {
  margin: 0;
  height: 100vh;
  min-height: 0;
  overflow: hidden;
  color-scheme: dark;
  color: var(--text, #e9eef8);
  font-family: var(--font, system-ui, -apple-system, "Segoe UI", sans-serif);
  font-size: 14px;
  line-height: 1.5;
  background: #050912;
  background-attachment: scroll;
  -webkit-font-smoothing: antialiased;
}
.ref-shell {
  display: grid;
  grid-template-columns: 276px minmax(0, 1fr);
  grid-template-rows: auto minmax(0, 1fr);
  height: 100vh;
}
.ref-toolbar {
  grid-column: 1 / -1;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 16px;
  padding: 10px 18px;
  background: rgba(8, 13, 26, 0.97);
  border-bottom: 1px solid rgba(148, 163, 184, 0.16);
  z-index: 3;
}
.ref-brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
.ref-brand-mark { display: flex; color: var(--accent, #5eead4); }
.ref-brand-mark svg { width: 22px; height: 22px; display: block; }
.ref-brand-text { font-size: 0.98rem; color: #f1f5fb; white-space: nowrap; }
.ref-brand-text strong { font-weight: 800; letter-spacing: -0.01em; }
.ref-brand-text span { color: #8fa0bb; font-weight: 600; margin-left: 2px; }
.ref-tag {
  font-size: 0.66rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.09em;
  padding: 3px 9px;
  border-radius: 999px;
  background: rgba(94, 234, 212, 0.1);
  color: var(--accent, #5eead4);
  border: 1px solid rgba(94, 234, 212, 0.25);
  white-space: nowrap;
}
.ref-pager { display: flex; align-items: center; gap: 8px; margin-left: auto; }
.ref-counter { font-family: var(--mono, ui-monospace, monospace); font-size: 0.76rem; color: #93a1ba; min-width: 58px; text-align: center; }
.ref-pager-btn {
  appearance: none;
  padding: 6px 12px;
  border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.22);
  background: rgba(148, 163, 184, 0.08);
  color: #e9eef8;
  font: inherit;
  font-size: 0.8rem;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.15s ease, border-color 0.15s ease;
}
.ref-pager-btn:hover { background: rgba(94, 234, 212, 0.12); border-color: rgba(94, 234, 212, 0.35); }
.ref-tools { display: flex; align-items: center; gap: 8px; min-width: 0; }
.ref-select-label { font-size: 0.7rem; text-transform: uppercase; letter-spacing: 0.1em; color: #6f7e98; font-weight: 700; white-space: nowrap; }
.ref-select {
  max-width: 230px;
  padding: 6px 10px;
  border-radius: 8px;
  border: 1px solid rgba(148, 163, 184, 0.22);
  background: #0c1326;
  color: #e9eef8;
  font: inherit;
  font-size: 0.8rem;
}
.ref-sidebar {
  display: flex;
  flex-direction: column;
  min-height: 0;
  background: #080d1a;
  border-right: 1px solid rgba(148, 163, 184, 0.14);
}
.ref-sidebar-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: 14px 16px 8px;
  font-size: 0.68rem;
  font-weight: 700;
  letter-spacing: 0.12em;
  text-transform: uppercase;
  color: #6f7e98;
}
.ref-sidebar-count { background: rgba(148, 163, 184, 0.14); color: #9ba8c0; border-radius: 999px; padding: 1px 8px; letter-spacing: 0; }
.ref-sidebar-scroll { flex: 1; min-height: 0; overflow-y: auto; padding: 0 10px 12px; }
.ref-group-title {
  margin: 14px 8px 6px;
  font-size: 0.64rem;
  font-weight: 700;
  letter-spacing: 0.13em;
  text-transform: uppercase;
  color: #7f8ca3;
}
.ref-group:first-child .ref-group-title { margin-top: 4px; }
.ref-nav-item {
  display: flex;
  align-items: baseline;
  gap: 9px;
  width: 100%;
  text-align: left;
  padding: 7px 9px;
  margin: 1px 0;
  border-radius: 8px;
  border: 1px solid transparent;
  background: transparent;
  color: #a9b5ca;
  font: inherit;
  font-size: 0.83rem;
  line-height: 1.35;
  cursor: pointer;
  transition: background 0.12s ease, color 0.12s ease;
}
.ref-nav-item:hover { background: rgba(148, 163, 184, 0.09); color: #eef3fb; }
.ref-nav-item.active { background: rgba(94, 234, 212, 0.1); border-color: rgba(94, 234, 212, 0.28); color: #e2fdf9; }
.ref-nav-num { flex: none; min-width: 18px; font-family: var(--mono, ui-monospace, monospace); font-size: 0.67rem; color: #66738c; }
.ref-nav-item.active .ref-nav-num { color: var(--accent, #5eead4); }
.ref-nav-text { flex: 1; min-width: 0; }
.ref-sidebar-foot {
  padding: 12px 16px 14px;
  border-top: 1px solid rgba(148, 163, 184, 0.12);
  font-size: 0.73rem;
  line-height: 1.5;
  color: #7b88a1;
}
.ref-sidebar-foot p { margin: 0 0 8px; }
.ref-sidebar-foot p:last-child { margin-bottom: 0; }
.ref-kbd-hint { display: flex; align-items: center; gap: 5px; }
.ref-kbd-hint kbd {
  font-family: var(--mono, ui-monospace, monospace);
  font-size: 0.68rem;
  padding: 1px 6px;
  border-radius: 5px;
  border: 1px solid rgba(148, 163, 184, 0.25);
  background: rgba(148, 163, 184, 0.08);
  color: #dfe7f4;
}
.ref-stage {
  min-width: 0;
  min-height: 0;
  overflow-y: auto;
  padding: 26px 28px 44px;
  background:
    radial-gradient(900px 480px at 15% -10%, rgba(94, 234, 212, 0.07), transparent 60%),
    radial-gradient(800px 480px at 95% 0%, rgba(129, 140, 248, 0.1), transparent 60%),
    #050912;
}
.ref-frame { max-width: 1400px; margin: 0 auto; }
.ref-screen-head { margin: 0 2px 18px; max-width: 1060px; }
.ref-screen-kicker { display: flex; align-items: center; gap: 10px; margin-bottom: 8px; }
.ref-group-chip {
  font-size: 0.66rem;
  font-weight: 700;
  letter-spacing: 0.1em;
  text-transform: uppercase;
  color: var(--accent, #5eead4);
  background: rgba(94, 234, 212, 0.1);
  border: 1px solid rgba(94, 234, 212, 0.25);
  border-radius: 999px;
  padding: 2px 9px;
}
.ref-pos { font-family: var(--mono, ui-monospace, monospace); font-size: 0.72rem; color: #7b88a1; }
.ref-screen-head h1 { margin: 0 0 6px; font-size: 1.42rem; line-height: 1.25; letter-spacing: -0.01em; color: #f1f5fb; font-weight: 750; }
.ref-screen-head p { margin: 0; color: #93a1ba; font-size: 0.9rem; line-height: 1.62; }

/* The frame reproduces the app's page background so each screen looks like the real page. */
.ref-app-frame,
.ref-modal-stage,
.ref-viewport-stage {
  position: relative;
  border-radius: 16px;
  border: 1px solid rgba(148, 163, 184, 0.2);
  overflow: hidden;
  box-shadow: 0 24px 70px rgba(0, 0, 0, 0.45);
  background:
    radial-gradient(1100px 620px at 12% -8%, rgba(94, 234, 212, 0.13), transparent 60%),
    radial-gradient(900px 520px at 92% -4%, rgba(129, 140, 248, 0.18), transparent 58%),
    radial-gradient(800px 600px at 50% 110%, rgba(163, 230, 53, 0.06), transparent 60%),
    var(--bg, #070b16);
}
/* Inside a frame the page flows naturally; the real app pins the header and uses 100vh. */
.ref-app-frame .app,
.ref-viewport-stage .app,
.ref-modal-bg .app { min-height: 0; }
.ref-modal-bg .app { min-height: 900px; }
.ref-viewport-stage { height: 990px; }
.ref-viewport-stage .app { min-height: 990px; }
.ref-app-frame .site-header,
.ref-viewport-stage .site-header,
.ref-modal-bg .site-header { position: static; }
.ref-app-frame .toast,
.ref-viewport-stage .toast { position: absolute; right: 22px; bottom: 22px; }

/* Modal screens: keep the dialog inside the frame and let the backdrop scroll there. */
.ref-modal-stage { height: 900px; }
.ref-modal-bg { position: absolute; inset: 0; overflow: hidden; pointer-events: none; }
.ref-modal-stage .modal-backdrop {
  position: absolute;
  inset: 0;
  overflow-y: auto;
  padding: 26px 18px 46px;
}
/* The real dialog caps its body at 68vh; pin it to the stage height so the
   settings modal always fits inside the reference frame and scrolls internally. */
.ref-modal-stage .settings-body { max-height: 620px; }
.ref-stage-foot {
  max-width: 1400px;
  margin: 18px auto 0;
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 8px 20px;
  color: #66738c;
  font-size: 0.76rem;
  line-height: 1.55;
}
.ref-stage-foot code { font-family: var(--mono, ui-monospace, monospace); font-size: 0.72rem; color: #8fa0bb; }
.ref-nav-item:focus-visible,
.ref-pager-btn:focus-visible,
.ref-select:focus-visible { outline: 2px solid var(--accent, #5eead4); outline-offset: 2px; }

@media (max-width: 960px) {
  .ref-shell { grid-template-columns: minmax(0, 1fr); }
  .ref-sidebar { display: none; }
  .ref-stage { padding: 18px 14px 36px; }
  .ref-tag { display: none; }
  .ref-pager { margin-left: auto; }
  .ref-tools { margin-left: auto; }
  .ref-screen-head h1 { font-size: 1.2rem; }
}
@media (max-width: 620px) {
  .ref-select-label { display: none; }
  .ref-pager { order: 3; margin-left: 0; width: 100%; justify-content: space-between; }
  .ref-tools { order: 2; margin-left: auto; flex: 1; justify-content: flex-end; }
  .ref-select { max-width: 100%; width: 100%; }
  .ref-modal-stage { height: 760px; }
  .ref-modal-bg .app { min-height: 760px; }
}
"""

SHELL_JS = r"""
(function () {
  'use strict';

  var screens = Array.prototype.slice.call(document.querySelectorAll('.ref-screen'));
  var order = screens.map(function (s) { return s.dataset.screen; });
  var byId = {};
  screens.forEach(function (s) { byId[s.dataset.screen] = s; });

  var stage = document.getElementById('refStage');
  var titleEl = document.getElementById('refTitle');
  var descEl = document.getElementById('refDesc');
  var groupEl = document.getElementById('refGroup');
  var posEl = document.getElementById('refPos');
  var counterEl = document.getElementById('refCounter');
  var selectEl = document.getElementById('refSelect');
  var navItems = Array.prototype.slice.call(document.querySelectorAll('.ref-nav-item'));
  var current = null;

  function pad(n) { return String(n).padStart(2, '0'); }

  function showScreen(id, opts) {
    opts = opts || {};
    if (!byId[id]) id = order[0];
    var screen = byId[id];
    var index = order.indexOf(id);
    current = id;

    screens.forEach(function (s) { s.hidden = s !== screen; });
    document.title = screen.dataset.title + ' — ScopeOS UI Reference';
    titleEl.textContent = screen.dataset.title;
    descEl.textContent = screen.dataset.desc;
    groupEl.textContent = screen.dataset.group;
    posEl.textContent = 'Screen ' + pad(index + 1) + ' of ' + pad(order.length);
    counterEl.textContent = pad(index + 1) + ' / ' + pad(order.length);

    navItems.forEach(function (item) {
      var on = item.dataset.refScreen === id;
      item.classList.toggle('active', on);
      if (on) { item.setAttribute('aria-current', 'true'); } else { item.removeAttribute('aria-current'); }
    });
    if (selectEl) selectEl.value = id;
    if (stage) stage.scrollTop = 0;

    if (!opts.fromHash) {
      try { history.replaceState(null, '', '#' + id); } catch (err) { /* file:// in some browsers */ }
    }
  }

  function step(delta) {
    var index = order.indexOf(current);
    showScreen(order[(index + delta + order.length) % order.length]);
  }

  // ---- AI trace viewer -----------------------------------------------------
  function setTraceOpen(root, open) {
    if (!root) return;
    var panel = root.querySelector('.trace-panel');
    var btn = root.querySelector('[data-trace-toggle]');
    var label = root.querySelector('[data-trace-label]');
    var caret = root.querySelector('.trace-toggle-caret');
    if (panel) panel.hidden = !open;
    root.classList.toggle('open', open);
    if (btn) btn.setAttribute('aria-expanded', String(open));
    if (label) label.textContent = (open ? 'Hide' : 'Show') + ' AI I/O (' + (root.dataset.countLabel || '') + ')';
    if (caret) caret.textContent = open ? '▾' : '▸';
  }

  function toggleTraceItem(item) {
    if (!item) return;
    var detail = item.querySelector('.trace-detail');
    var row = item.querySelector('.trace-row');
    var caret = item.querySelector('.trace-caret');
    var open = !item.classList.contains('expanded');
    item.classList.toggle('expanded', open);
    if (detail) detail.hidden = !open;
    if (row) row.setAttribute('aria-expanded', String(open));
    if (caret) caret.textContent = open ? '▾' : '▸';
  }

  // ---- Repo cards ----------------------------------------------------------
  function toggleRepo(card) {
    var details = card.querySelector('.repo-details');
    var summary = card.querySelector('.repo-summary');
    var btn = card.querySelector('[data-repo-toggle]');
    var hint = card.querySelector('[data-repo-hint]');
    var open = !card.classList.contains('expanded');
    card.classList.toggle('expanded', open);
    if (details) details.hidden = !open;
    if (summary) summary.setAttribute('aria-expanded', String(open));
    if (btn) {
      btn.setAttribute('aria-expanded', String(open));
      btn.textContent = open ? 'Hide details ▲' : 'View details ▼';
    }
    if (hint) {
      var text = hint.textContent || '';
      hint.textContent = open ? text.replace(/^Show/, 'Hide') : text.replace(/^Hide/, 'Show');
    }
  }

  // ---- Copy ----------------------------------------------------------------
  function legacyCopy(text) {
    try {
      var area = document.createElement('textarea');
      area.value = text;
      area.setAttribute('readonly', '');
      area.style.position = 'fixed';
      area.style.top = '-1000px';
      area.style.opacity = '0';
      document.body.appendChild(area);
      area.select();
      var ok = document.execCommand('copy');
      document.body.removeChild(area);
      return ok;
    } catch (err) {
      return false;
    }
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(
        function () { return true; },
        function () { return legacyCopy(text); }
      );
    }
    return Promise.resolve(legacyCopy(text));
  }

  // ---- Delegated clicks ----------------------------------------------------
  document.addEventListener('click', function (event) {
    var target = event.target;
    if (!target || !target.closest) return;

    var screenBtn = target.closest('[data-ref-screen]');
    if (screenBtn) {
      event.preventDefault();
      showScreen(screenBtn.dataset.refScreen);
      return;
    }

    var closeBtn = target.closest('[data-ref-close]');
    if (closeBtn) {
      event.preventDefault();
      showScreen(closeBtn.dataset.refClose);
      return;
    }

    var copyBtn = target.closest('[data-copy]');
    if (copyBtn) {
      if (copyBtn.disabled) return;
      var block = copyBtn.closest('.trace-block');
      var pre = block ? block.querySelector('.trace-pre') : null;
      if (!pre) return;
      copyText(pre.textContent || '').then(function (ok) {
        if (!ok) return;
        var old = copyBtn.textContent;
        copyBtn.textContent = 'Copied';
        copyBtn.classList.add('copied');
        window.setTimeout(function () {
          copyBtn.textContent = old;
          copyBtn.classList.remove('copied');
        }, 1200);
      });
      return;
    }

    var traceToggle = target.closest('[data-trace-toggle]');
    if (traceToggle) {
      var root = traceToggle.closest('.trace-viewer');
      var panel = root ? root.querySelector('.trace-panel') : null;
      setTraceOpen(root, panel ? panel.hidden : true);
      return;
    }

    var traceRow = target.closest('.trace-row');
    if (traceRow) {
      toggleTraceItem(traceRow.closest('.trace-item'));
      return;
    }

    var card = target.closest('.repo-card[data-repo-interactive]');
    if (card && target.closest('.repo-summary') && !target.closest('a')) {
      toggleRepo(card);
    }
  });

  // ---- Keyboard ------------------------------------------------------------
  document.addEventListener('keydown', function (event) {
    var target = event.target;

    if (event.key === 'Enter' || event.key === ' ') {
      if (!target || !target.closest || target !== target.closest('.repo-summary')) return;
      var card = target.closest('.repo-card[data-repo-interactive]');
      if (!card) return;
      event.preventDefault();
      toggleRepo(card);
      return;
    }

    if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey) return;
    if (target && target.closest && target.closest('input, textarea, select, [contenteditable="true"]')) return;
    if (event.key === 'ArrowLeft') {
      event.preventDefault();
      step(-1);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      step(1);
    }
  });

  var prevBtn = document.getElementById('refPrev');
  var nextBtn = document.getElementById('refNext');
  if (prevBtn) prevBtn.addEventListener('click', function () { step(-1); });
  if (nextBtn) nextBtn.addEventListener('click', function () { step(1); });
  if (selectEl) selectEl.addEventListener('change', function () { showScreen(selectEl.value); });

  // ---- Initial screen + hash ----------------------------------------------
  function hashId() {
    try { return decodeURIComponent(location.hash.replace(/^#/, '')); } catch (err) { return ''; }
  }

  var initial = hashId();
  showScreen(byId[initial] ? initial : order[0], { fromHash: true });

  window.addEventListener('hashchange', function () {
    var id = hashId();
    if (byId[id] && id !== current) showScreen(id, { fromHash: true });
  });
})();
"""


def latest_compiled_css() -> Path:
    candidates = sorted(DIST_ASSETS.glob("index-*.css"), key=lambda path: path.stat().st_mtime)
    if not candidates:
        raise SystemExit(
            "No compiled stylesheet found under frontend/dist/assets/.\n"
            "Run `npm run build` inside `frontend/` first, then re-run this script."
        )
    return candidates[-1]


def build_html(screens: list[dict], app_css: str, css_name: str) -> str:
    total = len(screens)
    first = screens[0]

    group_order: list[str] = []
    by_group: dict[str, list[tuple[int, dict]]] = {}
    for index, screen in enumerate(screens, start=1):
        group = screen["group"]
        if group not in by_group:
            by_group[group] = []
            group_order.append(group)
        by_group[group].append((index, screen))

    options: list[str] = []
    nav_groups: list[str] = []
    for group in group_order:
        items = by_group[group]
        options.append(
            f'<optgroup label="{e(group)}">'
            + "".join(
                f'<option value="{e(screen["id"])}">{e(NAV_LABELS.get(screen["id"], screen["title"]))}</option>'
                for _, screen in items
            )
            + "</optgroup>"
        )
        buttons = "".join(
            f'<button type="button" class="ref-nav-item" data-ref-screen="{e(screen["id"])}" title="{e(screen["title"])}">'
            f'<span class="ref-nav-num">{index:02d}</span>'
            f'<span class="ref-nav-text">{e(NAV_LABELS.get(screen["id"], screen["title"]))}</span></button>'
            for index, screen in items
        )
        nav_groups.append(f'<div class="ref-group"><div class="ref-group-title">{e(group)}</div>{buttons}</div>')

    sections: list[str] = []
    for screen in screens:
        sections.append(
            f'<section class="ref-screen" data-screen="{e(screen["id"])}" data-group="{e(screen["group"])}" '
            f'data-title="{e(screen["title"])}" data-desc="{e(screen["desc"])}" hidden>\n'
            f'{screen["fragment"]}\n</section>'
        )

    toolbar = (
        '<header class="ref-toolbar">\n'
        f'  <div class="ref-brand"><span class="ref-brand-mark" aria-hidden="true">{BRAND_SVG}</span>'
        f'<span class="ref-brand-text"><strong>ScopeOS</strong> <span>UI Reference</span></span>'
        f'<span class="ref-tag">{total} static screens</span></div>\n'
        '  <div class="ref-pager">'
        '<button type="button" class="ref-pager-btn" id="refPrev" aria-label="Previous screen">← Prev</button>'
        f'<span class="ref-counter" id="refCounter">01 / {total:02d}</span>'
        '<button type="button" class="ref-pager-btn" id="refNext" aria-label="Next screen">Next →</button>'
        "</div>\n"
        '  <div class="ref-tools">'
        '<label class="ref-select-label" for="refSelect">Jump to</label>'
        f'<select class="ref-select" id="refSelect" aria-label="Jump to screen">{"".join(options)}</select>'
        "</div>\n"
        "</header>"
    )

    sidebar = (
        '<aside class="ref-sidebar" aria-label="Reference screens">\n'
        f'  <div class="ref-sidebar-head"><span>All screens</span><span class="ref-sidebar-count">{total}</span></div>\n'
        f'  <nav class="ref-sidebar-scroll" aria-label="Screens">{"".join(nav_groups)}</nav>\n'
        '  <div class="ref-sidebar-foot">\n'
        "    <p>Static markup with fictional sample data, rendered from the React components and the compiled stylesheet. "
        "No backend, network, or live data is used.</p>\n"
        '    <p class="ref-kbd-hint"><kbd>←</kbd><kbd>→</kbd><span>step through screens</span></p>\n'
        "  </div>\n"
        "</aside>"
    )

    stage_foot = (
        '<footer class="ref-stage-foot">'
        "<span>Reference only — every screen is static. In the live app the AI trace panel and search-strategy details start collapsed, "
        "and every control is wired to the backend.</span>"
        f"<span>Generated by <code>scripts/build_ui_reference.py</code> · inlined stylesheet <code>{e(css_name)}</code></span>"
        "</footer>"
    )

    head = (
        SHELL_HEAD_OPEN
        + f"<title>{e(first['title'])} — ScopeOS UI Reference</title>\n"
        + "<style>\n"
        + app_css
        + "\n</style>\n<style>\n"
        + SHELL_CSS
        + "\n</style>\n</head>\n"
    )

    body = (
        '<body class="ref-body">\n<div class="ref-shell">\n'
        + toolbar
        + "\n"
        + sidebar
        + '\n<main class="ref-stage" id="refStage">\n<div class="ref-frame">\n'
        + '<div class="ref-screen-head">\n'
        + f'  <div class="ref-screen-kicker"><span class="ref-group-chip" id="refGroup">{e(first["group"])}</span>'
        + f'<span class="ref-pos" id="refPos">Screen 01 of {total:02d}</span></div>\n'
        + f'  <h1 id="refTitle">{e(first["title"])}</h1>\n'
        + f'  <p id="refDesc">{e(first["desc"])}</p>\n'
        + "</div>\n"
        + "\n".join(sections)
        + "\n</div>\n"
        + stage_foot
        + "\n</main>\n</div>\n<script>\n"
        + SHELL_JS
        + "\n</script>\n</body>\n</html>\n"
    )
    return head + body


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    css_path = latest_compiled_css()
    app_css = css_path.read_text(encoding="utf-8")

    if "@import" in app_css or re.search(r"url\(\s*['\"]?https?://", app_css):
        raise SystemExit(f"Refusing to inline {css_path.name}: it references external resources.")
    if "</style" in app_css.lower():
        raise SystemExit(f"Refusing to inline {css_path.name}: it contains a closing style tag.")

    screens = build_screen_payloads()
    document = build_html(screens, app_css, css_path.name)

    # Cheap self-checks so a broken generator fails loudly instead of shipping a blank screen.
    screen_sections = document.count('class="ref-screen"')
    if screen_sections != len(screens):
        raise SystemExit(f"Expected {len(screens)} screen sections, found {screen_sections}.")
    for screen in screens:
        if f'data-screen="{screen["id"]}"' not in document:
            raise SystemExit(f"Screen {screen['id']} is missing from the generated document.")
        if not screen["fragment"].strip():
            raise SystemExit(f"Screen {screen['id']} has an empty fragment.")

    OUTPUT.write_text(document.replace("\r\n", "\n"), encoding="utf-8")
    size_kb = OUTPUT.stat().st_size / 1024
    print(f"Wrote {OUTPUT} ({size_kb:.1f} KB) with {len(screens)} screens; inlined {css_path.name} ({len(app_css):,} chars).")
    if "--open" in args:
        webbrowser.open(OUTPUT.resolve().as_uri())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())




