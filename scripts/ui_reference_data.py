"""Sample data for UI.html (the static ScopeOS UI reference).

Everything here is fictional demo content used only to render the reference
screens.  The shapes intentionally mirror frontend/src/types.ts and
backend/schemas.py so the markup can be copied straight from the components.
"""

from __future__ import annotations

MODEL = "llama-3.3-70b-versatile"

SUGGESTED_SKILLS = [
    "Python",
    "TypeScript",
    "JavaScript",
    "React",
    "Node.js",
    "Go",
    "Rust",
    "Django",
    "FastAPI",
    "Godot",
    "C#",
    "Java",
    "Docker",
    "Machine Learning",
]

QUICK_NICHE_TAGS = [
    "CLI tools",
    "DevTools",
    "Self-hosted",
    "AI/ML tooling",
    "Game dev",
    "Web performance",
    "Audio/Media",
    "Security",
]

TRACE_STEP_LABELS = {
    "query_gen": "Query plan",
    "repo_scoring": "Repo score",
    "issue_scoring": "Issue score",
    "game_plan": "Game plan",
}

REASON_LABELS = {
    "stale_repo": "Stale repo",
    "stale_unknown": "Unknown last push",
    "already_assigned": "Already assigned",
    "linked_open_pr": "Linked open PR",
    "maintainer_inactive": "Inactive maintainers",
    "docs_missing": "No setup docs",
    "archived_repo": "Archived repo",
    "pr_backlog_congested": "Congested PR queue",
    "below_star_minimum": "Under 50 stars",
    "above_max_stars": "Above star cap",
    "mega_repo_excluded": "Mega-repo excluded",
    "fetch_error": "Fetch failed",
    "rate_limited": "GitHub rate limited",
    "timeline_unavailable": "Timeline unavailable",
    "busywork_translation": "Translation busywork",
    "busywork_docs_typo": "Docs/typo tweak",
    "busywork_version_bump": "Version bump",
    "busywork_meta_ticket": "Meta ticket",
}

RULE_LABELS = {
    "repo_fresh": "Recent commit",
    "unassigned": "Unassigned",
    "no_linked_open_pr": "No linked PR",
    "maintainer_active": "Active maintainers",
    "docs_present": "Setup docs",
    "pr_backlog_manageable": "Manageable PR queue",
}

PROFILE = {
    "handle": "octocat",
    "skills": ["Python", "TypeScript", "Rust"],
    "inferred_skills": ["Textual", "Docker", "FastAPI"],
    "languages": {"Python": 0.62, "TypeScript": 0.24, "Rust": 0.14},
    "niche": "CLI tools, Self-hosted",
    "domains": ["CLI tools", "Self-hosted", "DevTools", "Observability", "Backend & APIs"],
    "domain_topics": [
        "cli",
        "command-line",
        "terminal",
        "self-hosted",
        "homelab",
        "devtools",
        "debugging",
        "observability",
        "prometheus",
    ],
    "repo_count": 18,
    "top_repos": ["acme/termdeck", "kestrel-labs/pulseboard", "acme/flagctl"],
    "source": "mixed",
    "note": None,
}

# ---------------------------------------------------------------------------
# Game plans
# ---------------------------------------------------------------------------

TERMDECK_CONTRIBUTING = """# Contributing to TermDeck

Thanks for helping out! Bug fixes and small, focused features are welcome.

## Getting set up
1. Fork the repo and create a branch from `main`.
2. Create a virtualenv and run `pip install -e ".[dev]"`.
3. Run `pytest` and `ruff check .` before opening a PR.

## Pull requests
- Keep each PR focused on one issue; reference the issue number in the title.
- Add or update tests for behavioural changes.
- UI changes: include a screenshot or short recording in narrow (80x24) and wide terminals.

New contributors: comment on a `good first issue` or `help wanted` ticket to claim it before you start, and ask questions early in the issue thread."""

FLAGCTL_CONTRIBUTING = """# Contributing to flagctl

flagctl is a small Rust workspace and we try to review PRs within a day or two.

- Open an issue first for new flags or config syntax.
- Run `cargo fmt --all`, `cargo clippy --workspace --all-targets -- -D warnings` and `cargo test --workspace`.
- Keep CLI output snapshots up to date with `cargo insta review`.
- One logical change per PR, please; small PRs get merged fastest."""

SMITHY_CONTRIBUTING = """# Contributing to smithy

1. Start with an issue: describe the use case and the smallest change that solves it.
2. Install dev dependencies with `pip install -e ".[dev]"`.
3. Run `pytest -q`; cache-related changes must include a regression test.
4. For anything touching task hashing or the execution graph, post a short design note in the issue before writing code."""

PLANS = {
    "termdeck#142": {
        "files_to_read": [
            "termdeck/widgets/layout.py",
            "termdeck/config/schema.py",
            "termdeck/app.py",
            "tests/test_layout.py",
        ],
        "steps_markdown": """## Goal
Add a `compact` layout density that keeps the header, service status, and first widget usable at 80x24 without hiding the widget switcher.

## Steps
1. Read how `DashboardConfig` stores display settings in `termdeck/config/schema.py`, then add `density: Literal["comfortable", "compact"] = "comfortable"` with a migration default so existing configs keep working.
2. In `termdeck/widgets/layout.py`, compute row/column spans from the density and clamp each widget to a minimum of 4x3 cells. Keep the `LayoutGrid` API intact so plugins do not break.
3. Wire the setting to the command palette action `view.toggle_density` and add a `C` keybinding in `termdeck/app.py`.
4. Update the two snapshot tests in `tests/test_layout.py` and add an 80x24 compact snapshot with three stacked service widgets.

## Verify
```bash
pytest tests/test_layout.py tests/test_config.py -q
termdeck --config ./examples/demo.toml --size 80x24
```

## Notes for review
- Screenshot `comfortable` and `compact` at 80x24 and 120x40.
- Keep the change behind the config flag; do not alter default rendering.""",
    },
    "flagctl#88": {
        "files_to_read": [
            "src/commands/eval.rs",
            "src/output.rs",
            "tests/cli_eval.rs",
        ],
        "steps_markdown": """## Goal
Let `flagctl eval` emit machine-readable JSON so scripts can consume evaluation results without scraping the table output.

## Steps
1. Inspect the `Eval` subcommand and its `render_table` call in `src/commands/eval.rs`.
2. Add a `--json` flag with clap (`ArgAction::SetTrue`) and a `json` module in `src/output.rs` that serializes `EvalResult` with `serde_json`.
3. When the flag is set, print only JSON to stdout; send the existing "no rules matched" note to stderr.
4. Extend the CLI snapshot tests and add a JSON snapshot covering boolean, string, and variant flag values.

## Verify
```bash
cargo test eval -- --nocapture
cargo run -- eval --json --rule-set examples/flags.yaml
```

## Notes for review
- Keep the trailing newline and stable field order from `serde`.
- Default human-readable output must not change.""",
    },
    "pulseboard#203": {
        "files_to_read": [
            "src/components/MetricBoard.tsx",
            "src/hooks/useBoardFocus.ts",
            "src/lib/keymap.ts",
            "src/components/__tests__/MetricBoard.test.tsx",
        ],
        "steps_markdown": """## Goal
Make the metric board fully operable from the keyboard so the dashboard passes its own accessibility checklist.

## Steps
1. Read the board grid and card focus handling in `src/components/MetricBoard.tsx` and `src/hooks/useBoardFocus.ts`.
2. Add roving `tabIndex` for cards, Arrow/Home/End movement, and Enter to open the focused metric. Keep the shortcut map in `src/lib/keymap.ts` in sync.
3. Announce drill-down changes through the existing live region in `src/components/Announcer.tsx` and do not steal focus when a panel closes.
4. Add tests in `src/components/__tests__/MetricBoard.test.tsx` for arrow navigation, wrapping at the grid edges, Enter to open, and the axe smoke test.

## Verify
```bash
npm test -- --run MetricBoard
npm run test:a11y -- --grep "metric board"
```

## Notes for review
- Use the existing focus-ring tokens; do not add a new outline style.
- Include a keyboard-only recording or screenshots in the PR.""",
    },
}

# ---------------------------------------------------------------------------
# Issues (12 survivors across 4 repos)
# ---------------------------------------------------------------------------

ISSUE_BODIES = {
    "termdeck#142": """### Context
When the terminal is resized to 80x24 (or smaller), every widget keeps its comfortable padding and the dashboard scrolls vertically. The header and the first widget end up off-screen together on 13" laptops.

### Desired behaviour
- Add a compact display density that reduces vertical padding and tightens widget headers.
- Default stays `comfortable`; toggling is available from the command palette and a `C` keybinding.
- Compact mode must not hide the widget switcher.

### Acceptance
- At 80x24 with the demo config, the header, at least one widget, and the switcher are visible without scrolling.
- Existing snapshot tests still pass; add one compact-mode snapshot.

Happy to review a PR — comment here if you want to take this one.""",
    "termdeck#157": """TermDeck forgets the selected widget layout after a restart. Expected: the dashboard reopens with the same visible widgets and arrangement. Suggested approach: persist the layout through the existing settings store and load it on startup.""",
    "termdeck#163": """Plugin authors need a way to read the system clipboard without shelling out. Add a `clipboard.read()` hook to the plugin API, document it in `docs/plugins.md`, and keep the existing `os.exec` permission model.""",
    "flagctl#88": """`flagctl eval` only prints a table today. CI scripts would like `--json` output that includes the matched rule, variant, and reason. Please keep the default output unchanged and add snapshot coverage.""",
    "flagctl#91": """Rule files are re-read and re-parsed on every evaluation. Cache the parsed rule set keyed by path and modified time; expose `flagctl cache clear` if that is cheap to add. Benchmarks are in `benches/eval.rs`.""",
    "flagctl#97": """Add a `--quiet` flag to `flagctl watch` so the progress line can be suppressed in test scripts.""",
    "pulseboard#203": """The metric board can only be navigated with a mouse. Add keyboard navigation (arrow keys, Home/End, Enter to open) and make sure screen readers announce the selected metric. Follow the existing accessibility checklist in `docs/a11y.md`.""",
    "pulseboard#219": """Keep a short history of executed PromQL queries in a slide-over drawer so it is easy to re-run a previous query. Needs a design pass first — see the mockups linked below.""",
    "pulseboard#226": """The alert timeline chart is included in the initial bundle even when the alerts panel is closed. Lazy-load it with `React.lazy` and add a loading placeholder matching the card height.""",
    "pulseboard#231": """Trace rows only show the service name when the OTel resource attributes are already loaded. Add a small badge showing the service name and language from the trace summary endpoint.""",
    "smithy#64": """The task cache hashes files that are ignored by git, so switching branches invalidates the cache unnecessarily. Respect `.gitignore` when hashing inputs, with tests for nested ignore files.""",
    "smithy#70": """Add `--dry-run` to `smithy run` so contributors can see the task graph and commands without executing them.""",
}

ISSUE_LABELS = {
    "termdeck#142": ["good first issue", "help wanted", "ui"],
    "termdeck#157": ["good first issue", "state"],
    "termdeck#163": ["help wanted", "plugins"],
    "flagctl#88": ["good first issue", "cli"],
    "flagctl#91": ["help wanted", "performance"],
    "flagctl#97": ["good first issue"],
    "pulseboard#203": ["good first issue", "a11y"],
    "pulseboard#219": ["help wanted", "feature"],
    "pulseboard#226": ["good first issue", "performance"],
    "pulseboard#231": ["help wanted"],
    "smithy#64": ["help wanted", "cache"],
    "smithy#70": ["good first issue"],
}

ISSUES = [
    {
        "key": "termdeck#142",
        "repo_key": "termdeck",
        "number": 142,
        "title": "Add a compact mode for narrow terminals",
        "fit_score": 92,
        "effort": "3-8h",
        "skills": ["Python", "Textual", "UI"],
        "summary": "Clean widget-sizing entry point in the TUI layout code, well-scoped with screenshots and a clear expected behaviour. Real code work in a fast-reviewing repo that matches your CLI niche.",
        "red_flags": [
            "Two widget layout tests are snapshot-based — update them intentionally.",
            "Maintainer prefers a short approach comment before large refactors.",
        ],
        "comments": 7,
        "updated": "updated 2h ago",
        "author": "mira-h",
        "created": "2d ago",
        "updated_date": "Dec 24, 00:10",
        "plan_key": "termdeck#142",
        "body": ISSUE_BODIES["termdeck#142"],
        "labels": ISSUE_LABELS["termdeck#142"],
    },
    {
        "key": "termdeck#157",
        "repo_key": "termdeck",
        "number": 157,
        "title": "Persist selected widget layout between restarts",
        "fit_score": 81,
        "effort": "1-3h",
        "skills": ["Python", "SQLite"],
        "summary": "Small state-persistence task with existing settings helpers; tests are straightforward to add.",
        "red_flags": ["No explicit acceptance criteria"],
        "comments": 3,
        "updated": "updated 1d ago",
        "author": "jk-fields",
        "created": "3d ago",
        "updated_date": "Dec 23, 09:20",
        "plan_key": None,
        "body": ISSUE_BODIES["termdeck#157"],
        "labels": ISSUE_LABELS["termdeck#157"],
    },
    {
        "key": "termdeck#163",
        "repo_key": "termdeck",
        "number": 163,
        "title": "Plugin API: expose a clipboard hook",
        "fit_score": 76,
        "effort": "1-3h",
        "skills": ["Python"],
        "summary": "Real API work for plugin authors; maintainers have answered design questions in the thread.",
        "red_flags": [],
        "comments": 5,
        "updated": "updated 2d ago",
        "author": "sorensen",
        "created": "5d ago",
        "updated_date": "Dec 22, 18:04",
        "plan_key": None,
        "body": ISSUE_BODIES["termdeck#163"],
        "labels": ISSUE_LABELS["termdeck#163"],
    },
    {
        "key": "flagctl#88",
        "repo_key": "flagctl",
        "number": 88,
        "title": "Add JSON output to `flagctl eval`",
        "fit_score": 86,
        "effort": "1-3h",
        "skills": ["Rust", "CLI"],
        "summary": "Bounded CLI feature with an existing serialization layer and snapshot tests to extend. Small, responsive Rust repo with an empty PR queue.",
        "red_flags": [],
        "comments": 4,
        "updated": "updated 5h ago",
        "author": "devon-r",
        "created": "4d ago",
        "updated_date": "Dec 23, 21:45",
        "plan_key": "flagctl#88",
        "body": ISSUE_BODIES["flagctl#88"],
        "labels": ISSUE_LABELS["flagctl#88"],
    },
    {
        "key": "flagctl#91",
        "repo_key": "flagctl",
        "number": 91,
        "title": "Cache rule sets by file mtime",
        "fit_score": 79,
        "effort": "3-8h",
        "skills": ["Rust"],
        "summary": "Focused performance-oriented change in the evaluation core, with benchmarks already in the repo.",
        "red_flags": ["Touches hot path — ask before starting"],
        "comments": 2,
        "updated": "updated 2d ago",
        "author": "devon-r",
        "created": "6d ago",
        "updated_date": "Dec 22, 12:30",
        "plan_key": None,
        "body": ISSUE_BODIES["flagctl#91"],
        "labels": ISSUE_LABELS["flagctl#91"],
    },
    {
        "key": "flagctl#97",
        "repo_key": "flagctl",
        "number": 97,
        "title": "Support `--quiet` in watch mode",
        "fit_score": 71,
        "effort": "<1h",
        "skills": ["Rust", "CLI"],
        "summary": "Small flag plumbing task; nice warm-up but limited impact.",
        "red_flags": [],
        "comments": 1,
        "updated": "updated 4d ago",
        "author": "t-kimura",
        "created": "8d ago",
        "updated_date": "Dec 20, 16:12",
        "plan_key": None,
        "body": ISSUE_BODIES["flagctl#97"],
        "labels": ISSUE_LABELS["flagctl#97"],
    },
    {
        "key": "pulseboard#203",
        "repo_key": "pulseboard",
        "number": 203,
        "title": "Keyboard navigation for the metric board",
        "fit_score": 83,
        "effort": "3-8h",
        "skills": ["TypeScript", "React", "Accessibility"],
        "summary": "Well-described accessibility improvement with a component-level scope and existing test utilities. Strong observability domain match.",
        "red_flags": [],
        "comments": 9,
        "updated": "updated 1d ago",
        "author": "a11y-ana",
        "created": "7d ago",
        "updated_date": "Dec 23, 11:30",
        "plan_key": "pulseboard#203",
        "body": ISSUE_BODIES["pulseboard#203"],
        "labels": ISSUE_LABELS["pulseboard#203"],
    },
    {
        "key": "pulseboard#219",
        "repo_key": "pulseboard",
        "number": 219,
        "title": "Add a PromQL query history drawer",
        "fit_score": 74,
        "effort": "3-8h",
        "skills": ["TypeScript", "React"],
        "summary": "Nice feature in a hot area of the app, but it touches query state shared by several panels.",
        "red_flags": ["Design feedback still open"],
        "comments": 6,
        "updated": "updated 3d ago",
        "author": "p-martin",
        "created": "6d ago",
        "updated_date": "Dec 21, 14:05",
        "plan_key": None,
        "body": ISSUE_BODIES["pulseboard#219"],
        "labels": ISSUE_LABELS["pulseboard#219"],
    },
    {
        "key": "pulseboard#226",
        "repo_key": "pulseboard",
        "number": 226,
        "title": "Lazy-load the alert timeline chart",
        "fit_score": 69,
        "effort": "1-3h",
        "skills": ["TypeScript", "Performance"],
        "summary": "Straightforward bundle-size win, though maintainers want a profile attached first.",
        "red_flags": [],
        "comments": 2,
        "updated": "updated 5d ago",
        "author": "a11y-ana",
        "created": "5d ago",
        "updated_date": "Dec 19, 08:42",
        "plan_key": None,
        "body": ISSUE_BODIES["pulseboard#226"],
        "labels": ISSUE_LABELS["pulseboard#226"],
    },
    {
        "key": "pulseboard#231",
        "repo_key": "pulseboard",
        "number": 231,
        "title": "Show OTel service badges on trace rows",
        "fit_score": 66,
        "effort": "1-3h",
        "skills": ["TypeScript", "OpenTelemetry"],
        "summary": "Moderate domain fit; needs a small backend API addition to expose service names.",
        "red_flags": [],
        "comments": 3,
        "updated": "updated 6d ago",
        "author": "p-martin",
        "created": "5d ago",
        "updated_date": "Dec 18, 09:15",
        "plan_key": None,
        "body": ISSUE_BODIES["pulseboard#231"],
        "labels": ISSUE_LABELS["pulseboard#231"],
    },
    {
        "key": "smithy#64",
        "repo_key": "smithy",
        "number": 64,
        "title": "Respect `.gitignore` in task cache hashing",
        "fit_score": 75,
        "effort": "3-8h",
        "skills": ["Python", "Git"],
        "summary": "Meaningful DevTools improvement with a clear repro in the issue; the cache code is compact and tested.",
        "red_flags": ["Maintainer asked for a design comment first"],
        "comments": 8,
        "updated": "updated 3d ago",
        "author": "cache-ken",
        "created": "9d ago",
        "updated_date": "Dec 21, 17:50",
        "plan_key": None,
        "body": ISSUE_BODIES["smithy#64"],
        "labels": ISSUE_LABELS["smithy#64"],
    },
    {
        "key": "smithy#70",
        "repo_key": "smithy",
        "number": 70,
        "title": "Add `--dry-run` to `smithy run`",
        "fit_score": 68,
        "effort": "1-3h",
        "skills": ["Python", "CLI"],
        "summary": "Focused CLI flag with clear expected output; the execution path is moderately coupled.",
        "red_flags": [],
        "comments": 2,
        "updated": "updated 6d ago",
        "author": "build-bot-ella",
        "created": "6d ago",
        "updated_date": "Dec 18, 13:22",
        "plan_key": None,
        "body": ISSUE_BODIES["smithy#70"],
        "labels": ISSUE_LABELS["smithy#70"],
    },
]

# ---------------------------------------------------------------------------
# Repositories (9 scored; 4 have surviving issues and appear in Best Repos)
# ---------------------------------------------------------------------------

REPOS = {
    "termdeck": {
        "full_name": "acme/termdeck",
        "description": "Keyboard-first terminal dashboard for self-hosted services — widgets, SSH, and zero-config themes.",
        "default_branch": "main",
        "language": "Python",
        "topics": ["cli", "tui", "self-hosted", "monitoring"],
        "license": "MIT",
        "forks": 284,
        "stars": 2340,
        "last_pushed": "3h ago",
        "repo_fit_score": 91,
        "why_contribute": "A fast-moving Python TUI with a responsive maintainer who merges outside PRs quickly. Your terminal UI and self-hosted service experience maps directly to open widgets and plugin work.",
        "maintainer_speed": "fast",
        "median_merge_hours": 6.5,
        "first_time_friendliness": 0.62,
        "closed_prs_sampled": 10,
        "merged_prs_sampled": 8,
        "outside_merged_prs": 5,
        "commits_last_30d": 47,
        "open_prs": 14,
        "has_contributing": True,
        "contributing_path": "CONTRIBUTING.md",
        "contributing_excerpt": TERMDECK_CONTRIBUTING,
        "open_beginner_issues_count": 12,
        "issue_keys": ["termdeck#142", "termdeck#157", "termdeck#163"],
        "in_top": True,
    },
    "flagctl": {
        "full_name": "acme/flagctl",
        "description": "Typed feature-flag CLI and local evaluation server for self-hosted teams.",
        "default_branch": "main",
        "language": "Rust",
        "topics": ["rust", "cli", "feature-flags", "self-hosted"],
        "license": "Apache-2.0",
        "forks": 74,
        "stars": 860,
        "last_pushed": "2d ago",
        "repo_fit_score": 84,
        "why_contribute": "Small, well-tested Rust codebase with an empty PR queue and a documented review process; a great place to land a first systems PR in your niche.",
        "maintainer_speed": "fast",
        "median_merge_hours": 11.0,
        "first_time_friendliness": 0.5,
        "closed_prs_sampled": 10,
        "merged_prs_sampled": 6,
        "outside_merged_prs": 3,
        "commits_last_30d": 31,
        "open_prs": 6,
        "has_contributing": True,
        "contributing_path": "docs/CONTRIBUTING.md",
        "contributing_excerpt": FLAGCTL_CONTRIBUTING,
        "open_beginner_issues_count": 5,
        "issue_keys": ["flagctl#88", "flagctl#91", "flagctl#97"],
        "in_top": True,
    },
    "pulseboard": {
        "full_name": "kestrel-labs/pulseboard",
        "description": "Lightweight observability dashboard for Prometheus and OpenTelemetry metrics.",
        "default_branch": "main",
        "language": "TypeScript",
        "topics": ["observability", "prometheus", "opentelemetry", "dashboard"],
        "license": "MIT",
        "forks": 411,
        "stars": 3920,
        "last_pushed": "1d ago",
        "repo_fit_score": 78,
        "why_contribute": "Strong domain match on observability with approachable frontend issues, though reviews are slower and there is no CONTRIBUTING file.",
        "maintainer_speed": "moderate",
        "median_merge_hours": 31.0,
        "first_time_friendliness": 0.4,
        "closed_prs_sampled": 10,
        "merged_prs_sampled": 10,
        "outside_merged_prs": 4,
        "commits_last_30d": 23,
        "open_prs": 41,
        "has_contributing": False,
        "contributing_path": None,
        "contributing_excerpt": None,
        "open_beginner_issues_count": 9,
        "issue_keys": ["pulseboard#203", "pulseboard#219", "pulseboard#226", "pulseboard#231"],
        "in_top": True,
    },
    "smithy": {
        "full_name": "forgebuild/smithy",
        "description": "Reproducible dev environment runner and task cache for polyglot monorepos.",
        "default_branch": "main",
        "language": "Python",
        "topics": ["devtools", "cli", "build-system", "python"],
        "license": "MIT",
        "forks": 96,
        "stars": 1180,
        "last_pushed": "5d ago",
        "repo_fit_score": 72,
        "why_contribute": "Solid DevTools match with real code work available, but contributor docs are thin and merge odds are only average.",
        "maintainer_speed": "moderate",
        "median_merge_hours": 28.0,
        "first_time_friendliness": 0.33,
        "closed_prs_sampled": 9,
        "merged_prs_sampled": 6,
        "outside_merged_prs": 2,
        "commits_last_30d": 14,
        "open_prs": 22,
        "has_contributing": True,
        "contributing_path": "CONTRIBUTING.md",
        "contributing_excerpt": SMITHY_CONTRIBUTING,
        "open_beginner_issues_count": 4,
        "issue_keys": ["smithy#64", "smithy#70"],
        "in_top": True,
    },
    # Scored at the repo level, but no issue survived health checks -> not in Best Repos.
    "trailwatch": {
        "full_name": "mosaic-io/trailwatch",
        "description": "Tail and search logs from self-hosted services in your browser.",
        "default_branch": "main",
        "language": "TypeScript",
        "topics": ["observability", "logs", "self-hosted"],
        "license": "MIT",
        "forks": 38,
        "stars": 640,
        "last_pushed": "4d ago",
        "repo_fit_score": 69,
        "why_contribute": "Useful observability match, but the TypeScript codebase overlaps only part of your stack and open beginner issues were thin.",
        "maintainer_speed": "moderate",
        "median_merge_hours": 26.0,
        "first_time_friendliness": 0.4,
        "closed_prs_sampled": 10,
        "merged_prs_sampled": 5,
        "outside_merged_prs": 2,
        "commits_last_30d": 12,
        "open_prs": 9,
        "has_contributing": True,
        "contributing_path": "CONTRIBUTING.md",
        "contributing_excerpt": None,
        "open_beginner_issues_count": 2,
        "issue_keys": [],
        "in_top": False,
    },
    "lintpack": {
        "full_name": "tinyforge/lintpack",
        "description": "Fast, opinionated Python linter wrapper for pre-commit and CI.",
        "default_branch": "main",
        "language": "Python",
        "topics": ["devtools", "linter", "python", "cli"],
        "license": "MIT",
        "forks": 21,
        "stars": 420,
        "last_pushed": "6d ago",
        "repo_fit_score": 66,
        "why_contribute": "DevTools match with a tidy Python codebase; the smaller community means fewer ready-made starter issues.",
        "maintainer_speed": "moderate",
        "median_merge_hours": 19.0,
        "first_time_friendliness": 0.5,
        "closed_prs_sampled": 8,
        "merged_prs_sampled": 6,
        "outside_merged_prs": 3,
        "commits_last_30d": 9,
        "open_prs": 7,
        "has_contributing": True,
        "contributing_path": "CONTRIBUTING.md",
        "contributing_excerpt": None,
        "open_beginner_issues_count": 1,
        "issue_keys": [],
        "in_top": False,
    },
    "stacklite": {
        "full_name": "northstar-dev/stacklite",
        "description": "One-command local stacks for self-hosted Postgres, Redis and MinIO.",
        "default_branch": "main",
        "language": "Go",
        "topics": ["self-hosted", "docker-compose", "cli", "devtools"],
        "license": "Apache-2.0",
        "forks": 104,
        "stars": 910,
        "last_pushed": "1d ago",
        "repo_fit_score": 61,
        "why_contribute": "Good self-hosted fit, but the Go codebase is outside your main stack and PR reviews are slower.",
        "maintainer_speed": "moderate",
        "median_merge_hours": 36.0,
        "first_time_friendliness": 0.33,
        "closed_prs_sampled": 9,
        "merged_prs_sampled": 6,
        "outside_merged_prs": 2,
        "commits_last_30d": 18,
        "open_prs": 17,
        "has_contributing": True,
        "contributing_path": "CONTRIBUTING.md",
        "contributing_excerpt": None,
        "open_beginner_issues_count": 3,
        "issue_keys": [],
        "in_top": False,
    },
    "envsync": {
        "full_name": "quietloop/envsync",
        "description": "Sync .env files across machines with age-encrypted secrets.",
        "default_branch": "main",
        "language": "Rust",
        "topics": ["cli", "secrets", "self-hosted", "rust"],
        "license": "MIT",
        "forks": 18,
        "stars": 310,
        "last_pushed": "3d ago",
        "repo_fit_score": 58,
        "why_contribute": "Heuristic estimate (LLM fallback): early-stage Rust CLI in your niche, but no merged outside PRs were found in the sampled window.",
        "maintainer_speed": "unknown",
        "median_merge_hours": None,
        "first_time_friendliness": None,
        "closed_prs_sampled": 3,
        "merged_prs_sampled": 0,
        "outside_merged_prs": 0,
        "commits_last_30d": 6,
        "open_prs": 3,
        "has_contributing": False,
        "contributing_path": None,
        "contributing_excerpt": None,
        "open_beginner_issues_count": 2,
        "issue_keys": [],
        "in_top": False,
    },
    "reqlog": {
        "full_name": "lantern-oss/reqlog",
        "description": "Structured request logging middleware for FastAPI services.",
        "default_branch": "main",
        "language": "Python",
        "topics": ["self-hosted", "logging", "fastapi", "observability"],
        "license": "MIT",
        "forks": 11,
        "stars": 230,
        "last_pushed": "8d ago",
        "repo_fit_score": 55,
        "why_contribute": "Adjacent to your stack and self-hosted logging, but the repo is early and has few beginner issues.",
        "maintainer_speed": "slow",
        "median_merge_hours": 61.0,
        "first_time_friendliness": 0.25,
        "closed_prs_sampled": 4,
        "merged_prs_sampled": 4,
        "outside_merged_prs": 1,
        "commits_last_30d": 3,
        "open_prs": 5,
        "has_contributing": False,
        "contributing_path": None,
        "contributing_excerpt": None,
        "open_beginner_issues_count": 1,
        "issue_keys": [],
        "in_top": False,
    },
}

REPO_ORDER = [
    "termdeck",
    "flagctl",
    "pulseboard",
    "smithy",
    "trailwatch",
    "lintpack",
    "stacklite",
    "envsync",
    "reqlog",
]

TOP_REPO_KEYS = ["termdeck", "flagctl", "pulseboard", "smithy"]
TOP_PICK_KEYS = ["termdeck#142", "flagctl#88", "pulseboard#203"]

BOOKMARKED_URLS = {
    "https://github.com/acme/termdeck/issues/142",
    "https://github.com/acme/flagctl/issues/88",
    "https://github.com/kestrel-labs/pulseboard/issues/203",
}

GITHUB_QUERIES = [
    'is:issue is:open label:"good first issue" no:assignee "cli" "self-hosted" pushed:>2026-09-25',
    'is:issue is:open label:"help wanted" no:assignee "terminal" "devtools" pushed:>2026-09-25',
    'is:issue is:open label:"good first issue" no:assignee "devtools" "self-hosted" pushed:>2026-09-25',
]

WEB_QUERIES = [
    'new open source CLI tools self-hosted project github "good first issue"',
    'new open source self-hosted observability devtools project github "good first issue"',
]

WARNINGS = [
    "1 of 9 repo score(s) fell back to heuristic estimates: LLM returned invalid JSON after repair attempt: Expecting value: line 1 column 1 (char 0)",
    "Tavily web discovery returned 2 new repositories (1 duplicate skipped).",
]

REJECTION_COUNTS = {
    "stale_repo": 5,
    "busywork_docs_typo": 3,
    "already_assigned": 3,
    "below_star_minimum": 2,
    "busywork_translation": 2,
    "archived_repo": 1,
    "pr_backlog_congested": 1,
    "linked_open_pr": 1,
    "busywork_meta_ticket": 1,
}

STATS = {
    "discovered_issues": 64,
    "unique_repos": 14,
    "web_repos_found": 2,
    "issues_checked": 31,
    "issues_passed_filters": 12,
    "issues_scored": 12,
    "scoring_failures": 0,
    "repos_scored": 9,
    "repo_scoring_fallbacks": 1,
    "llm_calls": 26,
    "rejection_counts": REJECTION_COUNTS,
    "duration_seconds": 18.4,
}

TERMDECK_HEALTH = [
    {"rule": "repo_fresh", "passed": True, "detail": "Last commit 3 hours ago — inside the 90-day window."},
    {"rule": "unassigned", "passed": True, "detail": "No assignee on the issue."},
    {"rule": "no_linked_open_pr", "passed": True, "detail": "No open pull request references this issue."},
    {"rule": "maintainer_active", "passed": True, "detail": "2 maintainer replies in the last 30 days; median first reply 5.2h."},
    {"rule": "docs_present", "passed": True, "detail": "README.md and CONTRIBUTING.md both include setup steps."},
    {"rule": "pr_backlog_manageable", "passed": True, "detail": "14 open PRs — below the 100-PR congestion threshold."},
]

# ---------------------------------------------------------------------------
# Saved + History
# ---------------------------------------------------------------------------

BOOKMARKS = [
    {"key": "termdeck#142", "saved": "2h ago"},
    {"key": "flagctl#88", "saved": "5h ago"},
    {"key": "pulseboard#203", "saved": "1d ago"},
]

HISTORY = [
    {
        "scan_id": "a1f3c9e2",
        "created": "Dec 24, 02:14",
        "handle": "octocat",
        "skills": ["Python", "TypeScript", "Rust"],
        "status": "done",
        "top_score": 92,
        "issue_count": 12,
        "repo_count": 4,
        "duration_seconds": 18.4,
    },
    {
        "scan_id": "b7d2e4a1",
        "created": "Dec 22, 19:40",
        "handle": "octocat",
        "skills": ["Python", "TypeScript"],
        "status": "done",
        "top_score": 88,
        "issue_count": 9,
        "repo_count": 3,
        "duration_seconds": 14.2,
    },
    {
        "scan_id": "c9e1f6b3",
        "created": "Dec 19, 11:05",
        "handle": "octocat",
        "skills": ["Python"],
        "status": "done",
        "top_score": 81,
        "issue_count": 6,
        "repo_count": 2,
        "duration_seconds": 9.8,
    },
    {
        "scan_id": "d4a8c2f7",
        "created": "Dec 17, 08:22",
        "handle": None,
        "skills": ["Rust", "Go", "Docker", "CLI", "Self-hosted"],
        "status": "error",
        "top_score": 0,
        "issue_count": 0,
        "repo_count": 0,
        "duration_seconds": 3.1,
    },
]

SETTINGS = {
    "github_token": {"is_set": True, "last4": "9f2a"},
    "llm_base_url": "https://api.groq.com/openai/v1",
    "llm_api_key": {"is_set": True, "last4": "kQ7x"},
    "llm_model": MODEL,
    "tavily_api_key": {"is_set": True, "last4": "m4Tz"},
    "supabase_url": "https://scopeos-demo.supabase.co",
    "supabase_service_role_key": {"is_set": True, "last4": "x8Qp"},
    "github_configured": True,
    "supabase_configured": True,
    "web_search_configured": True,
    "env_file": ".env",
}

FORM_FILLED = {
    "handle": "octocat",
    "skills": ["Python", "TypeScript", "Rust"],
    "niche": "CLI tools, Self-hosted",
    "include_busywork": False,
    "max_stars": "",
    "include_mega": False,
}

FORM_EMPTY = {
    "handle": "",
    "skills": [],
    "niche": "",
    "include_busywork": False,
    "max_stars": "",
    "include_mega": False,
}
