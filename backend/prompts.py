"""Prompt templates and deterministic fallbacks for the LLM micro-agents."""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any

from .domains import domain_search_plan
from .filters import allows_busywork, classify_busywork
from .schemas import (
    GamePlan,
    InspectorAIResult,
    InspectorOpportunity,
    IssueCandidate,
    Profile,
    QueryPlan,
    RepoMeta,
    RepoScore,
    RepoSignals,
    TriageResult,
)

Message = dict[str, str]

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_THINK_OPEN = chr(60) + "think"
_THINK_CLOSE = chr(60) + "/think" + chr(62)
_THINK_BLOCK_RE = re.compile(
    r"(?is)"
    + re.escape(_THINK_OPEN)
    + r"\b[^"
    + re.escape(chr(62))
    + r"]*"
    + re.escape(chr(62))
    + r".*?"
    + re.escape(_THINK_CLOSE)
)


def truncate(text: str | None, limit: int) -> str:
    if not text:
        return ""
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n…[truncated]"


def profile_text(profile: Profile) -> str:
    parts = [f"Skills: {', '.join(profile.skills) if profile.skills else '(none provided)'}"]
    if profile.niche:
        parts.append(f"Niche / focus: {profile.niche}")
    if profile.domains:
        parts.append(f"Domains (explicit + inferred from repos): {', '.join(profile.domains[:8])}")
    if profile.domain_topics:
        tags = ", ".join(f"topic:{topic}" for topic in profile.domain_topics[:8])
        parts.append(f"Relevant GitHub topic tags: {tags}")
    if profile.handle:
        parts.append(f"GitHub handle: @{profile.handle}")
    if profile.languages:
        top = ", ".join(f"{lang} {round(share * 100)}%" for lang, share in list(profile.languages.items())[:5])
        parts.append(f"Language mix from public repos: {top}")
    if profile.top_repos:
        parts.append(f"Notable repos: {', '.join(profile.top_repos)}")
    return "\n".join(parts)


def strip_think_blocks(text: str) -> str:
    """Remove reasoning blocks (e.g. <think>...</think>) before JSON extraction.

    The raw response is still preserved verbatim for the AI trace viewer.
    """
    cleaned = _THINK_BLOCK_RE.sub("", text)
    lowered = cleaned.lower()
    open_idx = lowered.rfind(_THINK_OPEN)
    close_idx = lowered.rfind(_THINK_CLOSE)
    if open_idx != -1 and open_idx > close_idx:
        cleaned = cleaned[open_idx + len(_THINK_OPEN) :]
    return cleaned


def extract_json_object(text: str) -> dict[str, Any]:
    """Best-effort extraction of a JSON object from a model response."""
    if not text:
        raise ValueError("Empty response")
    raw = strip_think_blocks(text).strip()
    if not raw:
        raise ValueError("Empty response")
    if raw.startswith("```"):
        # Strip markdown code fences.
        raw = raw.strip("`")
        if raw.lower().startswith("json"):
            raw = raw[4:]
        raw = raw.strip()
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        start = raw.find("{")
        end = raw.rfind("}")
        if start == -1 or end <= start:
            raise ValueError("Response did not contain a JSON object")
        parsed = json.loads(raw[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("Expected a JSON object")
    return parsed


SCORE_BAND_LABELS = (
    "trivial_or_off_niche",
    "decent_but_generic",
    "strong_fit",
    "high_leverage",
    "unicorn",
)


def score_band(score: int) -> str:
    """Map a calibrated 0-100 score to its rubric band label."""
    if score < 0:
        score = 0
    if score > 100:
        score = 100
    if score <= 39:
        return SCORE_BAND_LABELS[0]
    if score <= 64:
        return SCORE_BAND_LABELS[1]
    if score <= 79:
        return SCORE_BAND_LABELS[2]
    if score <= 89:
        return SCORE_BAND_LABELS[3]
    return SCORE_BAND_LABELS[4]


# ---------------------------------------------------------------------------
# 1. Query generation
# ---------------------------------------------------------------------------

_LANGUAGE_QUALIFIERS = {
    "python": "Python", "typescript": "TypeScript", "javascript": "JavaScript",
    "react": "JavaScript", "react native": "JavaScript", "node.js": "JavaScript",
    "next.js": "TypeScript", "vue": "Vue", "angular": "TypeScript", "svelte": "Svelte",
    "go": "Go", "golang": "Go", "rust": "Rust", "java": "Java", "kotlin": "Kotlin",
    "c": "C", "c++": "C++", "c#": "C#", ".net": "C#", "ruby": "Ruby", "php": "PHP",
    "dart": "Dart", "flutter": "Dart", "swift": "Swift", "godot": "GDScript",
    "html": "HTML", "css": "CSS", "shell": "Shell", "elixir": "Elixir",
    "haskell": "Haskell", "scala": "Scala", "r": "R", "julia": "Julia", "lua": "Lua",
}


def fallback_query_plan(
    profile: Profile,
    *,
    now: datetime | None = None,
    max_queries: int = 5,
    max_repo_queries: int = 3,
) -> QueryPlan:
    """Deterministic queries used when the LLM is unavailable or returns junk.

    When the profile has a niche/domain focus, topic:<tag> queries and niche
    keywords are placed first so discovery is not limited to language filters.
    """
    now = now or datetime.now(timezone.utc)
    updated_since = (now - timedelta(days=30)).strftime("%Y-%m-%d")
    skills = profile.skills or []
    qualifiers: list[str] = []
    keywords: list[str] = []
    for skill in skills:
        key = skill.strip().lower()
        lang = _LANGUAGE_QUALIFIERS.get(key)
        if lang and f"language:{lang}" not in qualifiers:
            qualifiers.append(f"language:{lang}")
        elif key.replace(" ", "").replace(".", "").isalnum() and len(key) > 1:
            if key not in keywords:
                keywords.append(key)
        if len(qualifiers) >= 3:
            break

    terms = domain_search_plan(profile)
    has_focus = bool(terms.topics or terms.keywords)

    # Repo-first discovery: repository searches target the stack (and niche,
    # when present) instead of relying only on globally popular issues.
    # Star/pushed qualifiers are added later by the pipeline so the request's
    # star policy always applies.
    repo_queries: list[str] = []
    if has_focus:
        for index, topic in enumerate(terms.topics[:2]):
            base = f"{qualifiers[0]} topic:{topic}" if qualifiers else f"topic:{topic}"
            suffix = " good-first-issues:>0" if index == 0 else ""
            repo_queries.append(f"{base}{suffix}".strip())
        if terms.keywords:
            repo_queries.append(f'"{terms.keywords[0]}" good-first-issues:>0')
    for index, qualifier in enumerate(qualifiers[:3]):
        suffix = " good-first-issues:>0" if (index == 0 and not has_focus) else ""
        repo_queries.append(f"{qualifier}{suffix}".strip())
    for keyword in keywords[:2]:
        repo_queries.append(f'"{keyword}" good-first-issues:>0')
    repo_queries = list(dict.fromkeys(repo_queries))[:max_repo_queries]

    updated_clause = f"updated:>{updated_since}"

    def issue_query(label: str, extra: str = "") -> str:
        parts = ["is:issue", "is:open", f'label:"{label}"', "no:assignee"]
        if extra:
            parts.append(extra)
        parts.append(updated_clause)
        return " ".join(parts)

    # Build a wider, complementary query mix.  Every query is a real slice:
    # good-first-issue + help-wanted labels, bug/test/ci/docs/cli keyword
    # facets, and (when present) the contributor's niche keywords/languages.
    # The mix spreads facets across the available qualifiers so a small query
    # budget still covers both labels and every facet without duplicate work.
    candidate_queries: list[str] = []
    facets: list[tuple[str, str]] = [
        ("good first issue", "bug"),
        ("help wanted", "testing"),
        ("good first issue", "docs"),
        ("help wanted", "ci"),
        ("good first issue", "cli"),
    ]
    if has_focus:
        primary = terms.keywords[0] if terms.keywords else terms.topics[0]
        secondary = (
            terms.keywords[1]
            if len(terms.keywords) > 1
            else (terms.topics[1] if len(terms.topics) > 1 else primary)
        )
        qual = qualifiers[0] if qualifiers else ""
        for index, (label, term) in enumerate(facets):
            focus = f'"{primary}"' if index < 3 else ""
            extra = " ".join(part for part in (qual, focus, f'"{term}"') if part)
            candidate_queries.append(issue_query(label, extra))
        if secondary and secondary != primary:
            candidate_queries.append(issue_query("help wanted", f'"{secondary}"'))
        for qualifier in qualifiers[1:]:
            candidate_queries.append(issue_query("good first issue", f'{qualifier} "{primary}"'))
    else:
        for index, (label, term) in enumerate(facets):
            if qualifiers:
                extra = f'{qualifiers[index % len(qualifiers)]} "{term}"'
            elif keywords:
                extra = f'"{keywords[index % len(keywords)]}" "{term}"'
            else:
                extra = f'"{term}"'
            candidate_queries.append(issue_query(label, extra))
        # Additional language variants keep the fallback broad when there are
        # more qualifiers/keywords than facet slots.
        for qualifier in qualifiers:
            candidate_queries.append(issue_query("help wanted", f'{qualifier} "bug"'))
        for keyword in keywords:
            candidate_queries.append(issue_query("good first issue", f'"{keyword}" "docs"'))

    # Extra facets for callers with a larger query budget.
    extra_anchor = qualifiers[0] if qualifiers else (keywords[0] if keywords else "")
    if extra_anchor:
        candidate_queries.append(issue_query("help wanted", f'{extra_anchor} "github-actions"'))
        candidate_queries.append(issue_query("good first issue", f'{extra_anchor} "test"'))
    else:
        candidate_queries.append(issue_query("help wanted", '"github-actions"'))
        candidate_queries.append(issue_query("good first issue", '"test"'))
    if has_focus:
        primary = terms.keywords[0] if terms.keywords else terms.topics[0]
        candidate_queries.append(issue_query("help wanted", f'"{primary}" "cli"'))
    queries = list(dict.fromkeys(candidate_queries))[:max_queries]

    focus = skills[0] if skills else "open source"
    if profile.niche:
        web_queries = [
            f'new open source {profile.niche} {focus} project github "good first issue"',
            f'underrated open source {profile.niche} tools github {now.year}',
            f'open source {profile.niche} github "help wanted"',
        ]
    else:
        web_queries = [
            f'new open source {focus} project github "good first issue"',
            f'underrated open source {focus} tools github {now.year}',
        ]
    return QueryPlan(repo_queries=repo_queries, github_queries=queries, web_queries=web_queries)


def build_query_messages(profile: Profile, *, now: datetime | None = None) -> list[Message]:
    now = now or datetime.now(timezone.utc)
    updated_since = (now - timedelta(days=30)).strftime("%Y-%m-%d")
    system = (
        "You are a GitHub search expert helping a developer find smaller, active open-source repositories "
        "where their first pull request is likely to get merged.\n"
        "Return ONLY a JSON object with this exact shape:\n"
        '{"repo_queries": ["...", "..."], "github_queries": ["...", "..."], "web_queries": ["...", "..."]}\n\n'
        "NICHE / DOMAIN TARGETING (highest priority when the profile lists a Niche / focus, Domains, or topic tags):\n"
        "- Do NOT rely only on language:<Language>. Target the contributor's actual domain with topic:<tag> "
        "qualifiers (e.g. topic:cli, topic:self-hosted, topic:web-performance) and domain keywords.\n"
        "- Use the provided 'Relevant GitHub topic tags' as topic:<tag> in repo_queries and as plain keywords in "
        "github_queries.\n\n"
        "Rules for repo_queries (2 to 3 strings):\n"
        "- Each must be a GitHub REPOSITORY search query (not an issue query) for smaller, underrated, active projects.\n"
        "- Match the contributor's stack with language:<Language>, 1-2 short technical keywords, or topic:<topic>.\n"
        "- When the profile has a niche/domain, include at least one topic:<tag> query and one niche keyword query "
        "instead of generic language-only queries.\n"
        "- Optionally include good-first-issues:>0; prefer niche or emerging projects over generic mega-projects.\n"
        "- Do NOT add stars:, pushed:, archived:, fork:, repo:, user:, or org: qualifiers — ScopeOS injects the "
        "star sweet spot and freshness window automatically.\n\n"
        "Rules for github_queries (2 to 3 strings):\n"
        '- Each must be a valid GitHub issue search query. Always include: is:issue is:open no:assignee\n'
        '- Target beginner labels: label:"good first issue" or label:"help wanted" — always wrap these multi-word '
        "labels in double quotes (never write unquoted label:good first issue or label:help wanted)\n"
        f"- Include updated:>{updated_since} so stale repos are excluded (use updated:, never pushed:, in issue "
        "queries — pushed: is only valid for repository search)\n"
        "- Use at most one language:<Language> qualifier and/or one or two plain keywords per query\n"
        "- Narrow the search with language qualifiers or short technical keywords that match the user's stack\n"
        "- When a niche/domain is present, make at least one github_query combine the top language with a niche "
        "keyword and at least one use a niche keyword without a language qualifier\n"
        "- Do NOT use repo:, user:, or org: qualifiers\n"
        "- Vary queries across the user's skills/niche and across both labels; cover complementary "
        "facets such as bug fixes, testing/test, ci/github-actions, cli, and docs across the set "
        "(not every query needs a keyword — keep a few broad label + language slices)\n\n"
        "Rules for web_queries (2 to 3 strings):\n"
        "- Plain web search queries that would surface newer or underrated open-source projects on GitHub\n"
        "  matching the user's stack and niche, e.g. incl. site:github.com or 'good first issue'\n\n"
        "No markdown, no commentary, JSON only."
    )
    user = f"Contributor profile:\n{profile_text(profile)}\n\nGenerate the search plan."
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


# ---------------------------------------------------------------------------
# 2. Issue triage & scoring (one issue per call)
# ---------------------------------------------------------------------------

TRIAGE_SYSTEM = """You score a single open-source issue for how valuable and realistic a contribution it is for ONE specific contributor.

Be strict and calibrated. Reward real engineering impact + niche alignment over easy or minimal changes.

SCORING BANDS (fit_score 0-100; use the full range and do NOT cluster scores at 85-100):
- 0-39: Generic, off-niche, or trivial busywork. This includes translations/i18n/l10n (e.g. "add Portuguese", "translate ..."), typos/grammar/README wording/broken-link tweaks, pure label/version/dependency bumps, and "good first issue" meta-tickets with no concrete code work. Also score off-stack or vague/risky/stale issues here.
- 40-64: Decent tech match, but generic domain or low engineering impact.
- 65-79: Strong tech + niche match with meaningful code work (bug fix, feature, performance, refactor, tests, API/CLI behavior).
- 80-89: Rare, high-leverage PR in a very healthy repo: clear scope, strong niche alignment, real user impact, welcoming/fast maintainers, low competition.
- 90-100: Unicorn match: exact niche and stack, high-impact code work, very healthy repo, ideal scope, almost no competition.

Calibration rules:
- Reward impact + niche alignment heavily over easy or minimal changes; never give 80+ just because an issue is easy, small, or tagged "good first issue".
- Translations, typos, docs-only wording, broken links, label/version bumps, and meta-tickets MUST score in 0-39 unless the contributor's profile explicitly asks for that kind of task; even then cap them at 64 unless meaningful code is involved.
- Most real issues should land in 40-79. Reserve 80-89 for rare high-leverage work and 90-100 for a truly perfect unicorn match.
- If the issue's core work needs a stack the contributor does not have, score below 40. If the issue is vague, risky, or likely stale, score low and explain why in red_flags.

Return ONLY a JSON object with this exact shape:
{
  "fit_score": <integer 0-100>,
  "summary": "<1-2 plain-English sentences saying what the issue asks for and why it fits/doesn't fit>",
  "skills_needed": ["<skill>", "..."],
  "estimated_effort": "<one of: \\"<1h\\", \\"1-3h\\", \\"3-8h\\", \\">1 day\\">",
  "red_flags": ["<short concern>", "..."]
}
No markdown, no commentary, JSON only."""


def build_triage_messages(profile: Profile, issue: IssueCandidate, repo: RepoMeta) -> list[Message]:
    labels = ", ".join(issue.labels) if issue.labels else "(none)"
    verdict = classify_busywork(issue)
    prescreen = verdict.prompt_note()
    if verdict.is_busywork and allows_busywork(profile.niche):
        prescreen = (
            f"Deterministic pre-screen: likely low-value busywork ({verdict.category}: {verdict.detail}). "
            "The contributor explicitly asked for this kind of task, but it still scores 0-39 unless it "
            "requires meaningful code work (cap 64 even then)."
        )
    user = (
        f"CONTRIBUTOR PROFILE:\n{profile_text(profile)}\n\n"
        f"REPOSITORY: {repo.full_name}\n"
        f"Description: {repo.description or '(none)'}\n"
        f"Stars: {repo.stars} | Forks: {repo.forks} | Language: {repo.language or 'unknown'} | "
        f"License: {repo.license or 'unknown'}\n"
        f"Topics: {', '.join(repo.topics) if repo.topics else '(none)'}\n"
        f"Repo passed deterministic health checks: last push recent, active maintainers, docs present.\n\n"
        f"ISSUE #{issue.number}: {issue.title}\n"
        f"Labels: {labels}\n"
        f"Opened: {issue.created_at.isoformat() if issue.created_at else 'unknown'} | "
        f"Updated: {issue.updated_at.isoformat() if issue.updated_at else 'unknown'} | "
        f"Comments: {issue.comments_count} | Assignees: {', '.join(issue.assignees) or 'none'}\n"
        f"ISSUE BODY:\n{truncate(issue.body, 4000) or '(empty)'}\n\n"
        f"{prescreen}\n\n"
        "Score this issue for this contributor."
    )
    return [{"role": "system", "content": TRIAGE_SYSTEM}, {"role": "user", "content": user}]


# ---------------------------------------------------------------------------
# 3. PR game plan (top issues only)
# ---------------------------------------------------------------------------

GAME_PLAN_SYSTEM = """You help a first-time contributor get started on a specific GitHub issue.
You are given the issue, repository metadata, a trimmed repository file tree, and snippets from the README/CONTRIBUTING docs.

Return ONLY a JSON object with this exact shape:
{
  "steps_markdown": "<concise markdown: 4-8 numbered steps to understand the issue, find the relevant code, implement, test, and open a PR>",
  "files_to_read": ["<path from the provided tree to read first>", "..."]
}

Rules:
- Reference ONLY file paths that appear in the provided tree; never invent paths or commands.
- setup/test commands must come from the provided docs snippets or be clearly marked as typical for the stack.
- Steps must be specific to this issue and repo, not generic advice.
- files_to_read: 3-6 entries, most relevant first.
No code fences around the JSON, no commentary."""


def build_game_plan_messages(
    profile: Profile,
    issue: IssueCandidate,
    repo: RepoMeta,
    tree: list[str],
    contributing_path: str | None,
    docs_snippets: dict[str, str],
) -> list[Message]:
    snippets_text = "\n\n".join(f"--- {name} ---\n{truncate(text, 2500)}" for name, text in docs_snippets.items() if text)
    missing_hint = ""
    if contributing_path and contributing_path not in docs_snippets:
        missing_hint = f"\n(CONTRIBUTING file exists at {contributing_path}; contents were not loaded.)"
    user = (
        f"CONTRIBUTOR PROFILE:\n{profile_text(profile)}\n\n"
        f"REPOSITORY: {repo.full_name}\n"
        f"Description: {repo.description or '(none)'}\n"
        f"Language: {repo.language or 'unknown'} | Stars: {repo.stars} | Default branch: {repo.default_branch}\n"
        f"Topics: {', '.join(repo.topics) if repo.topics else '(none)'}\n\n"
        f"ISSUE #{issue.number}: {issue.title}\n"
        f"Labels: {', '.join(issue.labels) if issue.labels else '(none)'}\n"
        f"ISSUE BODY:\n{truncate(issue.body, 4000) or '(empty)'}\n\n"
        f"REPOSITORY FILE TREE (trimmed, {len(tree)} entries):\n" + ("\n".join(tree) if tree else "(tree unavailable)") + "\n\n"
        f"DOCS SNIPPETS:\n{snippets_text or '(none available)'}{missing_hint}\n\n"
        "Write the game plan for this issue."
    )
    return [{"role": "system", "content": GAME_PLAN_SYSTEM}, {"role": "user", "content": user}]


# ---------------------------------------------------------------------------
# 4. Repository scoring (one repo per call, before issue triage)
# ---------------------------------------------------------------------------

REPO_SCORE_SYSTEM = """You evaluate a GitHub repository as a place for ONE specific contributor to make a high-impact first contribution and keep contributing.

Return ONLY a JSON object with this exact shape:
{
  "repo_fit_score": <integer 0-100>,
  "why_contribute": "<2-3 plain-English sentences explaining why this repo is or is not a good place for this contributor to contribute>"
}

Score repo_fit_score from 0 to 100 using these strictly calibrated bands. Reward niche/domain alignment and real engineering impact over stars or easy/minimal tasks. Use the full range; do NOT cluster scores at 85-100.
- 0-39: Generic, off-niche, or trivial/docs-only venue with little meaningful engineering work for this contributor.
- 40-64: Decent tech match, but generic domain or low engineering impact.
- 65-79: Strong tech + niche match with meaningful code work to contribute.
- 80-89: Rare, high-leverage place to contribute in a very healthy repo: fast maintainers, outside PRs merged, active commits, approachable codebase, clear starter issues.
- 90-100: Unicorn match: exact niche and stack, very healthy fast-merging repo, multiple high-impact starter issues, strong fit for the contributor to grow here.

Calibration rules:
- Acceptance odds matter: recent commit activity, manageable open-PR backlog, how quickly recent PRs were merged or closed, and whether outside contributors get PRs merged. Smaller repos where maintainers merge quickly deserve a meaningfully higher score than large repos with slow or opaque review.
- Do not reward a repo just for being famous or having many stars; mega-repos with slow review or a heavy queue should score lower.
- Starter issues dominated by low-value busywork (translations, typos, docs wording, broken links, version bumps, meta-tickets) should pull the repo score down; a repo full of real bug/feature/performance work should score higher.
- Approachability matters: docs, CONTRIBUTING guide, repo size, and clarity of starter issues.
- In why_contribute, be specific: mention stack fit, niche/domain fit, codebase, and the concrete signals provided (stars, PR speed, outside-contributor merges, recent commits, PR queue, CONTRIBUTING guide).
No markdown, no commentary, JSON only."""


def _starter_issue_tag(issue: IssueCandidate) -> str:
    verdict = classify_busywork(issue)
    if verdict.is_busywork:
        return f"low-value busywork: {verdict.category}"
    if verdict.code_work:
        return "code work"
    return "unclear code work"


def build_repo_score_messages(
    profile: Profile,
    repo: RepoMeta,
    signals: RepoSignals,
    starter_issues: list[IssueCandidate],
    *,
    readme_excerpt: str = "",
    contributing_excerpt: str = "",
) -> list[Message]:
    speed_text = signals.maintainer_speed
    if signals.median_merge_hours is not None:
        speed_text += f" (median {signals.median_merge_hours:.1f} hours to merge/close)"
    friendliness_text = (
        f"{round(signals.first_time_friendliness * 100)}% of merged PRs in the sample were from outside contributors"
        if signals.first_time_friendliness is not None
        else "no merged PRs in the sample"
    )
    issue_lines: list[str] = []
    for issue in starter_issues[:4]:
        labels = ", ".join(issue.labels) if issue.labels else "no labels"
        issue_lines.append(
            f"- #{issue.number} {issue.title} [{labels}] ({_starter_issue_tag(issue)}) — "
            f"{truncate(issue.body, 280) or '(empty body)'}"
        )
    issues_text = "\n".join(issue_lines) if issue_lines else "(no starter issues captured)"
    user = (
        f"CONTRIBUTOR PROFILE:\n{profile_text(profile)}\n\n"
        f"REPOSITORY: {repo.full_name}\n"
        f"Description: {repo.description or '(none)'}\n"
        f"Language: {repo.language or 'unknown'} | Stars: {repo.stars} | Forks: {repo.forks} | "
        f"Open issues (incl. PRs): {repo.open_issues} | License: {repo.license or 'unknown'}\n"
        f"Topics: {', '.join(repo.topics) if repo.topics else '(none)'}\n"
        f"Last pushed: {repo.pushed_at.isoformat() if repo.pushed_at else 'unknown'}\n\n"
        f"REPO HEALTH SIGNALS:\n"
        f"- Recent closed PRs sampled: {signals.closed_prs_sampled} "
        f"(merged: {signals.merged_prs_sampled}, by outside contributors: {signals.outside_merged_prs})\n"
        f"- Maintainer speed: {speed_text}\n"
        f"- First-time friendliness: {friendliness_text}\n"
        f"- Commits in the last 30 days: {signals.commits_last_30d if signals.commits_last_30d is not None else 'unknown'}\n"
        f"- Open pull requests: {signals.open_prs if signals.open_prs is not None else 'unknown'}\n"
        f"- CONTRIBUTING guide: {'present' if signals.has_contributing else 'not found'}\n"
        f"- Open beginner-labeled issues: {signals.open_beginner_issues_count}\n\n"
        f"STARTER ISSUES:\n{issues_text}\n\n"
        f"README EXCERPT:\n{truncate(readme_excerpt, 1400) or '(not available)'}\n\n"
        f"CONTRIBUTING EXCERPT:\n{truncate(contributing_excerpt, 1000) or '(not available)'}\n\n"
        "Score this repository for this contributor."
    )
    return [{"role": "system", "content": REPO_SCORE_SYSTEM}, {"role": "user", "content": user}]


# ---------------------------------------------------------------------------
# 5. Repository inspector (open-issue analysis + proactive PR opportunities)
# ---------------------------------------------------------------------------

INSPECTOR_SYSTEM = """You inspect ONE GitHub repository for a contributor who wants their next merged pull request.
You receive repository metadata, health signals, a file tree, docs/manifest snippets, and the current open issues.

Return ONLY a JSON object with this exact shape:
{
  "issues": [
    {
      "number": <open issue number from the supplied list>,
      "fit_score": <integer 0-100>,
      "summary": "<1-2 plain-English sentences: what the issue asks and whether it is worth taking>",
      "testability": "<high | medium | low>",
      "testability_reason": "<1 short sentence explaining how a fix could be verified>",
      "estimated_effort": "<one of: \\"<1h\\", \\"1-3h\\", \\"3-8h\\", \\">1 day\\">",
      "red_flags": ["<short concrete concern>", "..."],
      "steps_markdown": "<4-7 numbered markdown steps for a concrete PR: read/understand, locate files, implement, test, open PR>",
      "files_to_read": ["<path that appears in the supplied tree>", "..."]
    }
  ],
  "opportunities": [
    {
      "title": "<concise PR title>",
      "category": "<ci | tests | docs | code | dx>",
      "evidence": "<exact, concrete evidence from the supplied tree/docs/manifests/health data>",
      "evidence_path": "<existing path or null>",
      "effort": "<one of: \\"<1h\\", \\"1-3h\\", \\"3-8h\\", \\">1 day\\">",
      "why_mergeable": "<why a maintainer is likely to merge this small PR>",
      "proposed_pr_steps": ["<step>", "..."]
    }
  ]
}

Rules for issues:
- Include ONLY issue numbers present in the supplied open-issues list. Analyze up to the requested maximum.
- Be calibrated (0-39 poor/off-top/trivial, 40-64 decent, 65-79 strong, 80-89 rare high-leverage, 90-100 unicorn).
- Reward clear scope, real code/tests/docs impact, healthy repo signals, and testability.
- Red flags must call out stale issues, assignees/claims, missing reproduction details, OS/platform mismatch, or open-ended design/refactor scope when present.
- testability is about whether the change can be verified with a focused test or clear manual check.
- steps_markdown must be specific to this issue and repository; reference only files in the supplied tree.
- If the issue is weak, say so plainly in summary and score it low.

Rules for opportunities:
- Propose 3-6 proactive, UNFILED pull requests (do not restate an open issue as an opportunity).
- Prefer low-risk, small, obviously useful PRs: missing CI, missing tests, missing contributor docs, small developer-experience or code-quality improvements.
- Every opportunity must cite exact evidence from the supplied context (an existing path, a missing path, a manifest field, a workflow gap, or a measured health signal). Never invent files or commands.
- evidence_path must be an existing path from the supplied tree or null.
- Vary categories when the evidence supports it: ci, tests, docs, code, dx.
- If opportunities are not requested, return an empty "opportunities" array.
- No markdown fences, no commentary, JSON only."""


def build_inspector_messages(
    repo: RepoMeta,
    *,
    languages: dict[str, int],
    stack: list[str],
    signals: RepoSignals,
    ci_status: str,
    ci_workflows: list[str],
    has_contributing: bool,
    contributing_path: str | None,
    has_tests: bool,
    top_level_tree: list[str],
    tree: list[str],
    docs_snippets: dict[str, str],
    manifests: dict[str, str],
    issues: list[IssueCandidate],
    deterministic_opportunities: list[InspectorOpportunity],
    include_ai_ideas: bool,
    max_issues: int,
) -> list[Message]:
    lang_text = ", ".join(f"{name} {count}" for name, count in list(languages.items())[:6]) or (repo.language or "unknown")
    docs_text = "\n\n".join(
        f"--- {name} ---\n{truncate(text, 1800)}" for name, text in docs_snippets.items() if text
    ) or "(none available)"
    manifests_text = "\n\n".join(
        f"--- {name} ---\n{truncate(text, 1400)}" for name, text in manifests.items() if text
    ) or "(no package.json / pyproject.toml fetched)"
    issue_lines: list[str] = []
    for issue in issues[:max_issues]:
        labels = ", ".join(issue.labels) if issue.labels else "(none)"
        assignees = ", ".join(issue.assignees) if issue.assignees else "(unassigned)"
        issue_lines.append(
            f"- #{issue.number} {issue.title}\n"
            f"  Labels: {labels} | Assignees: {assignees} | Comments: {issue.comments_count} | "
            f"Updated: {issue.updated_at.isoformat() if issue.updated_at else 'unknown'}\n"
            f"  Body: {truncate(issue.body, 1400) or '(empty body)'}"
        )
    issues_text = "\n".join(issue_lines) if issue_lines else "(no open issues returned)"
    fallback_lines = [
        f"- [{opp.category}] {opp.title} — evidence: {opp.evidence}"
        for opp in deterministic_opportunities[:6]
    ]
    fallback_text = "\n".join(fallback_lines) if fallback_lines else "(none)"
    user = (
        f"REPOSITORY: {repo.full_name}\n"
        f"Description: {repo.description or '(none)'}\n"
        f"Languages: {lang_text}\nStack: {', '.join(stack) or (repo.language or 'unknown')}\n"
        f"Stars: {repo.stars} | Forks: {repo.forks} | License: {repo.license or 'unknown'} | "
        f"Default branch: {repo.default_branch}\n"
        f"Topics: {', '.join(repo.topics) if repo.topics else '(none)'}\n"
        f"Last pushed: {repo.pushed_at.isoformat() if repo.pushed_at else 'unknown'}\n\n"
        f"HEALTH SIGNALS:\n"
        f"- Open PRs: {signals.open_prs if signals.open_prs is not None else 'unknown'}\n"
        f"- Maintainer speed: {signals.maintainer_speed} | median merge hours: "
        f"{signals.median_merge_hours if signals.median_merge_hours is not None else 'unknown'}\n"
        f"- Closed PRs sampled: {signals.closed_prs_sampled} (merged {signals.merged_prs_sampled}, "
        f"outside contributors {signals.outside_merged_prs})\n"
        f"- First-time friendliness: {signals.first_time_friendliness if signals.first_time_friendliness is not None else 'unknown'}\n"
        f"- Commits last 30d: {signals.commits_last_30d if signals.commits_last_30d is not None else 'unknown'}\n"
        f"- CI status: {ci_status} | workflows: {', '.join(ci_workflows) or 'none'}\n"
        f"- Tests detected: {'yes' if has_tests else 'no'}\n"
        f"- CONTRIBUTING: {'yes' if has_contributing else 'no'}"
        f"{f' ({contributing_path})' if contributing_path else ''}\n\n"
        f"TOP-LEVEL TREE:\n{', '.join(top_level_tree) or '(unavailable)'}\n\n"
        f"FILE TREE (trimmed, {len(tree)} entries):\n"
        + ("\n".join(tree[:140]) if tree else "(unavailable)")
        + f"\n\nDOCS:\n{docs_text}\n\nMANIFESTS:\n{manifests_text}\n\n"
        + (f"OPEN ISSUES ({len(issues[:max_issues])}):\n{issues_text}\n\n")
        + f"DETERMINISTIC CANDIDATE OPPORTUNITIES (reference only; improve or replace with better evidence):\n{fallback_text}\n\n"
        + (
            "Analyze every supplied open issue and propose 3-6 proactive unfiled-PR opportunities."
            if include_ai_ideas
            else "Analyze every supplied open issue; do not propose opportunities (return an empty opportunities array)."
        )
    )
    return [{"role": "system", "content": INSPECTOR_SYSTEM}, {"role": "user", "content": user}]


def inspector_schema_hint() -> str:
    return (
        "issues (array of objects: number, fit_score, summary, testability, testability_reason, "
        "estimated_effort, red_flags, steps_markdown, files_to_read), "
        "opportunities (array of objects: title, category, evidence, evidence_path, effort, "
        "why_mergeable, proposed_pr_steps)"
    )


# ---------------------------------------------------------------------------
# Validation helpers used by the LLM client's repair loop
# ---------------------------------------------------------------------------


def describe_validation_error(exc: Exception) -> str:
    return str(exc)[:1500]


def triage_schema_hint() -> str:
    return ", ".join(TriageResult.model_fields)


def game_plan_schema_hint() -> str:
    return ", ".join(GamePlan.model_fields)


def repo_score_schema_hint() -> str:
    return ", ".join(RepoScore.model_fields)


def query_plan_schema_hint() -> str:
    return ", ".join(QueryPlan.model_fields)


def inspector_result_schema_hint() -> str:
    return ", ".join(InspectorAIResult.model_fields)
