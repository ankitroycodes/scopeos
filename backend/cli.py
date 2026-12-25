"""ScopeOS command-line interface.

Usage:
    python -m backend.cli --handle octocat --skills Python,React
    python -m backend.cli --skills Godot --json
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import uuid
from typing import Any

from .config import get_settings
from .db import Storage
from .github_client import GitHubClient
from .llm_client import LLMClient
from .pipeline import Pipeline, PipelineError
from .schemas import ProfileRequest, RankedIssue, ScanEvent, ScanResult
from .web_search import TavilyProvider


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="scopeos", description="Find active, beginner-friendly open-source issues.")
    parser.add_argument("--handle", help="GitHub username to infer skills from", default=None)
    parser.add_argument("--skills", help="Comma-separated skills (e.g. Python,React,Godot)", default="")
    parser.add_argument("--niche", help="Optional niche/focus (e.g. 'CLI tools', 'Self-hosted, observability')", default=None)
    parser.add_argument("--include-busywork", action="store_true", help="Include translations, typos, docs tweaks, and other low-value busywork")
    parser.add_argument("--max-stars", type=int, default=None, help="Optional star ceiling for repos (default sweet spot caps at 5000)")
    parser.add_argument("--include-mega-repos", action="store_true", help="Allow repos with 20,000+ stars (penalized, excluded by default)")
    parser.add_argument("--json", action="store_true", help="Print the full scan result as JSON")
    parser.add_argument("--quiet", action="store_true", help="Do not print progress events to stderr")
    return parser


def _format_issue(ranked: RankedIssue, index: int | None = None) -> str:
    prefix = f"{index}. " if index is not None else ""
    lines = [
        f"{prefix}{ranked.fit_score}/100 · {ranked.repo.full_name}#{ranked.issue.number} — {ranked.issue.title}",
        f"   URL: {ranked.issue.url}",
        f"   Effort: {ranked.estimated_effort} | Skills needed: {', '.join(ranked.skills_needed) or 'n/a'} | Repo stars: {ranked.repo.stars}",
        f"   Why: {ranked.summary}",
    ]
    if ranked.red_flags:
        lines.append(f"   Red flags: {'; '.join(ranked.red_flags)}")
    if ranked.game_plan:
        lines.append("   Game plan:")
        for step_line in ranked.game_plan.steps_markdown.splitlines():
            lines.append(f"     {step_line}")
        if ranked.game_plan.files_to_read:
            lines.append(f"   Read first: {', '.join(ranked.game_plan.files_to_read)}")
    return "\n".join(lines)


def format_result(result: ScanResult) -> str:
    stats = result.stats
    lines: list[str] = []
    lines.append("=" * 72)
    lines.append(f"ScopeOS scan {result.scan_id}")
    lines.append("=" * 72)
    profile = result.profile
    handle_txt = f"@{profile.handle}" if profile.handle else "(no handle)"
    lines.append(f"Profile: {handle_txt} | Skills: {', '.join(profile.skills)}")
    if profile.niche:
        lines.append(f"Niche/focus: {profile.niche}")
    if profile.domains:
        lines.append(f"Domains: {', '.join(profile.domains)}")
    if profile.note:
        lines.append(f"Note: {profile.note}")
    lines.append(
        f"Stats: discovered {stats.discovered_issues} issues / {stats.unique_repos} repos → "
        f"checked {stats.issues_checked} → passed filters {stats.issues_passed_filters} → "
        f"scored {stats.issues_scored} (LLM calls: {stats.llm_calls}, {stats.duration_seconds}s)"
    )
    if stats.rejection_counts:
        reasons = ", ".join(f"{code}: {count}" for code, count in sorted(stats.rejection_counts.items(), key=lambda kv: -kv[1]))
        lines.append(f"Filtered out: {reasons}")
    if result.warnings:
        lines.append("Warnings:")
        lines.extend(f"  - {warning}" for warning in result.warnings)
    lines.append("")
    if not result.top_picks and not result.top_repos:
        lines.append("No matching issues found.")
        return "\n".join(lines)
    if result.top_repos:
        lines.append("BEST REPOS")
        lines.append("-" * 72)
        for i, repo in enumerate(result.top_repos, start=1):
            speed = repo.maintainer_speed
            if repo.median_merge_hours is not None:
                speed = f"{speed} (median {repo.median_merge_hours:.1f}h)"
            friendliness = (
                f"{round(repo.first_time_friendliness * 100)}% outside PRs merged"
                if repo.first_time_friendliness is not None
                else "unknown"
            )
            lines.append(
                f"{i}. {repo.repo_fit_score}/100 · {repo.full_name} — {repo.stars} stars · "
                f"{speed} · {friendliness} · {repo.open_prs if repo.open_prs is not None else '?'} open PRs"
            )
            lines.append(f"   URL: {repo.html_url}")
            if repo.why_contribute:
                lines.append(f"   Why: {repo.why_contribute}")
            if repo.contributing_path:
                lines.append(f"   Contributing: {repo.contributing_path}")
            if repo.starter_issues:
                lines.append("   Starter issues: " + ", ".join(f"#{i.issue.number}" for i in repo.starter_issues))
            lines.append("")
    if not result.top_picks:
        return "\n".join(lines).rstrip() + "\n"
    lines.append("TOP PICKS (with game plans)")
    lines.append("-" * 72)
    for i, ranked in enumerate(result.top_picks, start=1):
        lines.append(_format_issue(ranked, i))
        lines.append("")
    top_urls = {(p.repo.full_name, p.issue.number) for p in result.top_picks}
    others = [
        ranked
        for repo in result.repos
        for ranked in repo.issues
        if (ranked.repo.full_name, ranked.issue.number) not in top_urls
    ]
    if others:
        lines.append("OTHER MATCHES")
        lines.append("-" * 72)
        for i, ranked in enumerate(others, start=len(result.top_picks) + 1):
            lines.append(_format_issue(ranked, i))
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


async def run(args: argparse.Namespace) -> int:
    settings = get_settings()
    manual_skills = [s.strip() for s in (args.skills or "").split(",") if s.strip()]
    request = ProfileRequest(
        handle=args.handle,
        skills=manual_skills,
        niche=args.niche,
        include_busywork=args.include_busywork,
        max_stars=args.max_stars,
        include_mega_repos=args.include_mega_repos,
    )

    storage = Storage(settings)
    github = GitHubClient(settings.github_token, api_url=settings.github_api_url, max_attempts=settings.retry_max_attempts)
    llm = LLMClient(settings)
    web = TavilyProvider(settings.tavily_api_key) if settings.tavily_api_key else None
    pipeline = Pipeline(settings, github=github, llm=llm, web_provider=web, storage=storage)

    async def emit(event: ScanEvent) -> None:
        if args.quiet:
            return
        if event.type in ("stage_started", "stage_progress", "warning", "error", "done"):
            print(f"[{event.stage}] {event.message}", file=sys.stderr)

    scan_id = str(uuid.uuid4())
    try:
        result = await pipeline.run_scan(scan_id, request, emit)
        await storage.save_scan("cli", result)
    except PipelineError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        await github.aclose()
        await llm.aclose()
        if web is not None:
            await web.aclose()
        await storage.aclose()

    if args.json:
        print(result.model_dump_json(indent=2))
    else:
        print(format_result(result))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.handle and not args.skills:
        parser.error("Provide --handle and/or --skills.")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
