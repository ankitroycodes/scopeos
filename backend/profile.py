"""Profile ingestion: infer a contributor's stack from public GitHub repos."""

from __future__ import annotations

import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from .domains import infer_profile_focus, normalize_niche
from .schemas import Profile

HANDLE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")

# Topics that reliably signal a concrete tool/framework skill.
_TOPIC_SKILLS = {
    "react": "React", "reactjs": "React", "nextjs": "Next.js", "next.js": "Next.js",
    "vue": "Vue", "vuejs": "Vue", "nuxt": "Nuxt", "svelte": "Svelte", "sveltekit": "SvelteKit",
    "angular": "Angular", "tailwindcss": "Tailwind CSS", "nodejs": "Node.js", "node": "Node.js",
    "express": "Express", "nestjs": "NestJS", "django": "Django", "flask": "Flask",
    "fastapi": "FastAPI", "spring-boot": "Spring Boot", "dotnet": ".NET", "godot": "Godot",
    "godot-engine": "Godot", "unity": "Unity", "unreal-engine": "Unreal Engine",
    "pytorch": "PyTorch", "tensorflow": "TensorFlow", "docker": "Docker", "kubernetes": "Kubernetes",
    "terraform": "Terraform", "graphql": "GraphQL", "react-native": "React Native",
    "flutter": "Flutter", "laravel": "Laravel", "rails": "Ruby on Rails", "dart": "Dart",
    "kotlin": "Kotlin", "swift": "Swift", "php": "PHP", "ruby": "Ruby", "rust": "Rust",
    "golang": "Go", "typescript": "TypeScript", "javascript": "JavaScript", "python": "Python",
    "machine-learning": "Machine Learning", "llm": "LLM", "openai": "OpenAI API",
    "cli": "CLI", "automation": "Automation", "html": "HTML", "css": "CSS",
    "unity3d": "Unity", "game-development": "Game Development", "gamedev": "Game Development",
}


def is_valid_handle(handle: str | None) -> bool:
    return bool(handle and HANDLE_RE.match(handle.strip().lstrip("@")))


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _recency_weight(pushed_at: datetime | None, now: datetime) -> float:
    if pushed_at is None:
        return 0.2
    age = now - pushed_at
    if age <= timedelta(days=180):
        return 1.0
    if age <= timedelta(days=365):
        return 0.6
    return 0.3


def build_profile(
    handle: str | None,
    raw_repos: list[dict[str, Any]],
    manual_skills: list[str] | None = None,
    *,
    now: datetime | None = None,
    readmes: dict[str, str] | None = None,
    niche: str | None = None,
) -> Profile:
    """Build a Profile from GitHub ``/users/{handle}/repos`` payloads, READMEs, and manual skills.

    ``readmes`` maps ``full_name`` (or repo ``name``) to README text and is used
    (with repo descriptions and GitHub topics) to infer the contributor's
    domains/niche.  ``niche`` is the optional explicit "Niche / Focus" input.
    """
    now = now or datetime.now(timezone.utc)
    manual = list(dict.fromkeys(s.strip() for s in (manual_skills or []) if s and s.strip()))
    normalized_niche = normalize_niche(niche)

    owned = [r for r in raw_repos if not r.get("fork") and not r.get("archived")]
    language_weights: dict[str, float] = {}
    topic_counter: Counter[str] = Counter()
    for repo in owned:
        weight = _recency_weight(_parse_dt(repo.get("pushed_at")), now)
        language = repo.get("language")
        if language:
            language_weights[language] = language_weights.get(language, 0.0) + weight
        for topic in repo.get("topics") or []:
            mapped = _TOPIC_SKILLS.get(str(topic).lower())
            if mapped:
                topic_counter[mapped] += 1

    total = sum(language_weights.values())
    languages_sorted = sorted(language_weights.items(), key=lambda kv: (-kv[1], kv[0]))
    languages = {lang: round(weight / total, 3) for lang, weight in languages_sorted[:8]} if total > 0 else {}

    inferred: list[str] = []
    for lang, _ in languages_sorted[:4]:
        if lang not in inferred:
            inferred.append(lang)
    for skill, _ in topic_counter.most_common(8):
        if skill.lower() not in {s.lower() for s in inferred}:
            inferred.append(skill)
    inferred = inferred[:8]

    manual_keys = {s.lower() for s in manual}
    skills = manual + [s for s in inferred if s.lower() not in manual_keys]

    top_repos = [
        r.get("name") or r.get("full_name") or ""
        for r in sorted(owned, key=lambda r: (-int(r.get("stargazers_count") or 0), r.get("name") or ""))[:3]
    ]
    top_repos = [name for name in top_repos if name]

    domains, domain_topics, _ = infer_profile_focus(
        owned,
        readmes=readmes,
        weight_for_repo=lambda repo: _recency_weight(_parse_dt(repo.get("pushed_at")), now),
        niche=normalized_niche,
    )

    if handle and manual:
        source = "mixed"
    elif handle:
        source = "github"
    else:
        source = "manual"

    note = None
    if handle and not raw_repos:
        note = f"No public repositories found for @{handle}; add skills manually for better matches."
    elif handle and raw_repos and not owned:
        note = f"@{handle} only has forked/archived public repositories; add skills manually for better matches."
    elif not skills and not normalized_niche and not domains:
        note = "No skills inferred yet. Add skills manually so queries can be targeted."

    return Profile(
        handle=handle,
        skills=skills,
        inferred_skills=inferred,
        languages=languages,
        niche=normalized_niche,
        domains=domains,
        domain_topics=domain_topics,
        repo_count=len(raw_repos),
        top_repos=top_repos,
        source=source,
        note=note,
    )
