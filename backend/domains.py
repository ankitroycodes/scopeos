"""Deterministic niche/domain detection and query-term helpers.

The contributor can type a free-text niche and/or pick quick tags, and ScopeOS
also infers domains from the GitHub topics, descriptions, and READMEs of their
public repositories.  This module is pure (no network/LLM) so query steering is
predictable and easy to unit test.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable

from .schemas import Profile

# Quick-pick tags rendered in the UI.  Each maps to a DomainSpec below (or is
# matched via its aliases, e.g. "AI/ML tooling", "Game dev").
QUICK_NICHE_TAGS: tuple[str, ...] = (
    "CLI tools",
    "DevTools",
    "Self-hosted",
    "AI/ML tooling",
    "Game dev",
    "Web performance",
    "Audio/Media",
    "Security",
)


@dataclass(frozen=True)
class DomainSpec:
    name: str
    aliases: tuple[str, ...]
    topics: tuple[str, ...]
    keywords: tuple[str, ...]


DOMAIN_SPECS: tuple[DomainSpec, ...] = (
    DomainSpec(
        "CLI tools",
        (
            "cli", "command-line", "command line", "terminal", "terminal ui", "terminal app",
            "tui", "shell tool", "shell tools", "argparse", "clap", "cobra", "cli app", "cli tool",
        ),
        ("cli", "command-line", "terminal", "tui", "cli-app"),
        ("cli", "terminal", "command line", "tui"),
    ),
    DomainSpec(
        "DevTools",
        (
            "devtools", "dev tools", "developer tools", "developer-tools", "debugger", "linter",
            "formatter", "profiler", "build tool", "code editor", "language server", "lsp",
            "developer tooling", "dev tooling",
        ),
        ("developer-tools", "devtools", "debugging", "linter", "code-editor"),
        ("devtools", "developer tools", "debugger", "linter"),
    ),
    DomainSpec(
        "Self-hosted",
        (
            "self-hosted", "self hosted", "selfhosted", "self-hosting", "homelab", "home server",
            "docker compose", "docker-compose", "self host",
        ),
        ("self-hosted", "homelab", "selfhosted", "docker", "docker-compose"),
        ("self-hosted", "self hosted", "homelab", "docker"),
    ),
    DomainSpec(
        "AI/ML tooling",
        (
            "ai/ml", "ai", "artificial intelligence", "machine learning", "ml", "llm", "llms",
            "rag", "inference", "embeddings", "embedding", "pytorch", "tensorflow", "neural network",
            "generative ai", "agent framework", "vector database", "fine-tuning", "langchain", "openai",
            "ai tooling", "ml tooling",
        ),
        ("ai", "machine-learning", "llm", "artificial-intelligence", "generative-ai"),
        ("ai", "llm", "machine learning", "ai tooling"),
    ),
    DomainSpec(
        "Game dev",
        (
            "game dev", "game-dev", "gamedev", "game development", "game engine", "godot", "unity",
            "unreal", "unreal engine", "pygame", "roguelike", "indie game", "game jam", "game tools",
        ),
        ("game-development", "gamedev", "godot", "game-engine", "game-dev", "gamedev-tools"),
        ("game development", "gamedev", "game engine", "godot"),
    ),
    DomainSpec(
        "Web performance",
        (
            "web performance", "web-performance", "webperf", "core web vitals", "lighthouse",
            "bundle size", "bundle-size", "page speed", "pagespeed", "web vitals", "web perf",
        ),
        ("web-performance", "webperf", "lighthouse", "core-web-vitals", "performance"),
        ("web performance", "webperf", "web vitals", "bundle size"),
    ),
    DomainSpec(
        "Audio/Media",
        (
            "audio", "media", "music", "video", "ffmpeg", "streaming", "podcast", "synthesizer",
            "dsp", "codec", "video player", "audio player", "sound", "media player", "audio processing",
        ),
        ("audio", "media", "music", "video", "ffmpeg", "audio-processing"),
        ("audio", "media", "music", "video", "ffmpeg"),
    ),
    DomainSpec(
        "Security",
        (
            "security", "cybersecurity", "cyber security", "infosec", "cryptography", "encryption",
            "vulnerability", "vulnerabilities", "authentication", "authorization", "zero trust",
            "penetration testing", "pentest", "oauth", "jwt", "security tooling", "security tools",
        ),
        ("security", "cybersecurity", "cryptography", "infosec", "security-tools"),
        ("security", "cybersecurity", "cryptography", "vulnerability"),
    ),
    DomainSpec(
        "Observability",
        (
            "observability", "monitoring", "tracing", "telemetry", "opentelemetry", "prometheus",
            "grafana", "metrics", "log aggregation", "distributed tracing",
        ),
        ("observability", "monitoring", "opentelemetry", "prometheus", "logging", "telemetry"),
        ("observability", "monitoring", "telemetry", "tracing"),
    ),
    DomainSpec(
        "DevOps & Infra",
        (
            "devops", "infrastructure", "kubernetes", "k8s", "terraform", "ci/cd", "deployment",
            "infrastructure as code", "helm", "serverless", "container orchestration",
        ),
        ("devops", "kubernetes", "terraform", "infrastructure", "ci-cd", "infrastructure-as-code"),
        ("devops", "kubernetes", "terraform", "infrastructure"),
    ),
    DomainSpec(
        "Backend & APIs",
        (
            "backend", "back-end", "rest api", "graphql", "microservice", "microservices",
            "web framework", "api server", "http server", "api gateway",
        ),
        ("api", "backend", "graphql", "microservices", "rest-api"),
        ("backend", "api", "graphql", "microservices"),
    ),
    DomainSpec(
        "Frontend & UI",
        (
            "frontend", "front-end", "ui library", "component library", "design system", "react",
            "vue", "svelte", "css framework", "accessibility", "web ui",
        ),
        ("frontend", "ui", "react", "vue", "design-system", "component-library"),
        ("frontend", "ui", "components", "design system"),
    ),
    DomainSpec(
        "Data & Analytics",
        (
            "data pipeline", "data engineering", "etl", "analytics", "dataframe", "data science",
            "data visualization", "charting", "parquet", "data processing",
        ),
        ("data", "data-pipeline", "analytics", "data-visualization", "etl"),
        ("data pipeline", "analytics", "data visualization", "etl"),
    ),
    DomainSpec(
        "Databases",
        (
            "database", "databases", "sql", "nosql", "postgres", "postgresql", "sqlite", "mysql",
            "mongodb", "redis", "query engine", "orm",
        ),
        ("database", "sql", "postgresql", "sqlite", "orm", "query-engine"),
        ("database", "sql", "query engine", "postgres"),
    ),
    DomainSpec(
        "Testing & QA",
        (
            "testing", "test framework", "test runner", "qa", "fuzzing", "fuzzer", "test coverage",
            "mocking", "e2e testing", "end-to-end testing",
        ),
        ("testing", "test-framework", "fuzzing", "qa", "pytest"),
        ("testing", "test framework", "fuzzing", "e2e"),
    ),
    DomainSpec(
        "Mobile",
        (
            "mobile", "ios", "android", "react native", "flutter", "swiftui", "jetpack compose",
            "mobile app",
        ),
        ("mobile", "ios", "android", "flutter", "react-native"),
        ("mobile", "ios", "android", "flutter"),
    ),
)

_SPECS_BY_NAME = {spec.name: spec for spec in DOMAIN_SPECS}
_SPEC_INDEX = {spec.name: index for index, spec in enumerate(DOMAIN_SPECS)}

_NOISE_TOPICS = frozenset(
    {
        "hacktoberfest", "good-first-issue", "help-wanted", "opensource", "open-source", "github",
        "python", "javascript", "typescript", "java", "go", "golang", "rust", "c", "c++", "c#",
        "ruby", "php", "html", "css", "shell", "kotlin", "swift", "dart", "elixir", "lua",
    }
)
_TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,34}$")
_SLUG_STRIP_RE = re.compile(r"[^a-z0-9]+")


@dataclass(frozen=True)
class SearchTerms:
    """Topic tags and keywords used to steer discovery toward a niche."""

    topics: tuple[str, ...] = ()
    keywords: tuple[str, ...] = ()


def _alias_pattern(alias: str) -> re.Pattern[str]:
    escaped = re.escape(alias.lower())
    escaped = escaped.replace(r"\ ", r"[\s\-]+").replace(r"\-", r"[\s\-]+")
    return re.compile(rf"(?<![a-z0-9]){escaped}(?![a-z0-9])")


_ALIAS_PATTERNS: tuple[tuple[DomainSpec, tuple[re.Pattern[str], ...]], ...] = tuple(
    (spec, tuple(_alias_pattern(alias) for alias in spec.aliases)) for spec in DOMAIN_SPECS
)


def normalize_niche(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = " ".join(str(value).split()).strip()
    return cleaned or None


def _clean_topic(value: Any) -> str | None:
    topic = str(value or "").strip().lower().strip("#")
    if not topic or not _TOPIC_RE.match(topic) or topic in _NOISE_TOPICS:
        return None
    return topic


def slugify_terms(value: str | None, *, max_terms: int = 2) -> list[str]:
    """Turn free-text niche segments into GitHub-topic-like slugs."""
    if not value:
        return []
    slugs: list[str] = []
    for segment in re.split(r"[,;|]+", value):
        words = [word for word in _SLUG_STRIP_RE.split(segment.lower()) if word][:3]
        if not words:
            continue
        slug = "-".join(words)[:35].strip("-")
        if len(slug) >= 2 and slug not in slugs:
            slugs.append(slug)
        if len(slugs) >= max_terms:
            break
    return slugs


def detect_domains(text: str | None) -> list[str]:
    """Return canonical domain names mentioned in ``text`` (spec order)."""
    if not text:
        return []
    lowered = str(text).lower()
    found: list[str] = []
    for spec, patterns in _ALIAS_PATTERNS:
        if any(pattern.search(lowered) for pattern in patterns):
            found.append(spec.name)
    return found


def domains_for_niche(niche: str | None) -> list[str]:
    """Canonical domains explicitly named by the user's niche text."""
    normalized = normalize_niche(niche)
    if not normalized:
        return []
    return detect_domains(normalized)


def spec_keywords(domains: Iterable[str]) -> list[str]:
    keywords: list[str] = []
    for domain in domains:
        spec = _SPECS_BY_NAME.get(domain)
        if spec is None:
            continue
        for keyword in spec.keywords:
            if keyword not in keywords:
                keywords.append(keyword)
    return keywords


def spec_topics(domains: Iterable[str]) -> list[str]:
    topics: list[str] = []
    for domain in domains:
        spec = _SPECS_BY_NAME.get(domain)
        if spec is None:
            continue
        for topic in spec.topics:
            if topic not in topics:
                topics.append(topic)
    return topics


def domain_search_plan(profile: Profile, *, max_topics: int = 4, max_keywords: int = 5) -> SearchTerms:
    """Topics + keywords for query generation, blending explicit and inferred focus."""
    explicit = domains_for_niche(profile.niche)
    inferred = [name for name in profile.domains if name in _SPECS_BY_NAME]
    ordered_domains: list[str] = []
    for name in explicit + inferred:
        if name not in ordered_domains:
            ordered_domains.append(name)

    # Lead with one signature topic per matched domain, then the contributor's
    # own topic tags, then the remaining per-domain topics. This guarantees a
    # multi-domain niche is represented instead of being crowded out by one
    # domain's long topic list.
    primary_topics: list[str] = []
    secondary_topics: list[str] = []
    for domain in ordered_domains:
        spec = _SPECS_BY_NAME.get(domain)
        if spec is None or not spec.topics:
            continue
        primary_topics.append(spec.topics[0])
        secondary_topics.extend(spec.topics[1:])
    fallback_slugs = slugify_terms(profile.niche) if profile.niche else []
    topics: list[str] = []
    for topic in primary_topics + list(profile.domain_topics) + secondary_topics + fallback_slugs:
        cleaned = _clean_topic(topic)
        if cleaned and cleaned not in topics:
            topics.append(cleaned)

    keywords: list[str] = []
    if profile.niche:
        niche_segments = [seg.strip() for seg in re.split(r"[,;|]+", profile.niche) if seg.strip()]
        for segment in niche_segments:
            matched = detect_domains(segment)
            if matched:
                for keyword in spec_keywords(matched):
                    if keyword not in keywords:
                        keywords.append(keyword)
            else:
                cleaned = " ".join(segment.lower().split())
                if cleaned and len(cleaned) <= 60 and cleaned not in keywords:
                    keywords.append(cleaned)
    for keyword in spec_keywords(ordered_domains):
        if keyword not in keywords:
            keywords.append(keyword)
    # If the niche was pure free text, make sure its cleaned form leads.
    if profile.niche and not explicit:
        cleaned_niche = normalize_niche(profile.niche)
        if cleaned_niche:
            lowered = cleaned_niche.lower()
            if lowered not in keywords:
                keywords.insert(0, lowered)
            else:
                keywords.remove(lowered)
                keywords.insert(0, lowered)

    return SearchTerms(topics=tuple(topics[:max_topics]), keywords=tuple(keywords[:max_keywords]))


def infer_profile_focus(
    raw_repos: list[dict[str, Any]],
    *,
    readmes: dict[str, str] | None = None,
    weight_for_repo: Any = None,
    niche: str | None = None,
    max_domains: int = 8,
    max_topics: int = 10,
) -> tuple[list[str], list[str], list[str]]:
    """Infer ``(domains, domain_topics, niche_domains)`` from a user's repos.

    ``weight_for_repo`` is an optional callable returning the recency weight for
    a raw repo dict.  ``niche_domains`` are the canonical domains named
    explicitly in ``niche``, split out so callers can prioritize them.
    """
    readmes = readmes or {}
    normalized_niche = normalize_niche(niche)
    explicit_domains = domains_for_niche(normalized_niche)

    domain_weights: dict[str, float] = {}
    raw_topic_weights: dict[str, float] = {}
    for repo in raw_repos:
        owner = repo.get("owner") or {}
        owner_login = owner.get("login") if isinstance(owner, dict) else None
        name = str(repo.get("name") or "")
        full_name = str(repo.get("full_name") or (f"{owner_login}/{name}" if owner_login and name else ""))
        weight = float(weight_for_repo(repo)) if weight_for_repo is not None else 1.0
        topics: list[str] = []
        for raw_topic in repo.get("topics") or []:
            cleaned = _clean_topic(raw_topic)
            if cleaned:
                topics.append(cleaned)
                raw_topic_weights[cleaned] = raw_topic_weights.get(cleaned, 0.0) + weight
        readme = ""
        if readmes:
            readme = readmes.get(full_name) or readmes.get(name) or ""
        text = " ".join(
            part for part in (str(repo.get("description") or ""), " ".join(topics), readme[:6000]) if part
        )
        for domain in detect_domains(text):
            domain_weights[domain] = domain_weights.get(domain, 0.0) + weight

    inferred_domains = [
        name
        for name, _ in sorted(
            domain_weights.items(), key=lambda kv: (-kv[1], _SPEC_INDEX.get(kv[0], 999))
        )
    ]
    domains: list[str] = list(explicit_domains)
    for name in inferred_domains:
        if name not in domains:
            domains.append(name)
    if normalized_niche and not explicit_domains:
        domains.insert(0, normalized_niche)
    domains = domains[:max_domains]

    topics: list[str] = []
    # Explicit niche canonical topics lead, then the contributor's own GitHub
    # topics (so their real niche tags steer searches), then inferred-domain tags.
    for topic in spec_topics(explicit_domains):
        if topic not in topics:
            topics.append(topic)
    if normalized_niche and not explicit_domains:
        for slug in slugify_terms(normalized_niche):
            if slug not in topics:
                topics.append(slug)
    for topic, _ in sorted(raw_topic_weights.items(), key=lambda kv: (-kv[1], kv[0])):
        if topic not in topics:
            topics.append(topic)
            if len(topics) >= max_topics:
                break
    for topic in spec_topics(domains):
        if topic not in topics and len(topics) < max_topics:
            topics.append(topic)
    return domains, topics[:max_topics], list(explicit_domains)
