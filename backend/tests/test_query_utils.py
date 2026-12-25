from datetime import datetime, timezone

import pytest

from backend.prompts import fallback_query_plan
from backend.query_utils import normalize_issue_query
from backend.schemas import Profile


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "is:issue is:open label:good first issue no:assignee pushed:>2026-11-24",
            'is:issue is:open label:"good first issue" no:assignee updated:>2026-11-24',
        ),
        (
            "is:issue is:open label:help wanted language:Python pushed:>2026-11-24",
            'is:issue is:open label:"help wanted" language:Python updated:>2026-11-24',
        ),
        (
            "is:issue is:open label:Good   First Issue pushed:<2020-01-01",
            'is:issue is:open label:"good first issue" updated:<2020-01-01',
        ),
        (
            'is:issue is:open label:"good first issue" updated:>2026-11-24',
            'is:issue is:open label:"good first issue" updated:>2026-11-24',
        ),
        (
            "is:issue is:open label:good first issue",
            'is:issue is:open label:"good first issue"',
        ),
        (
            "is:issue is:open label:help wanted",
            'is:issue is:open label:"help wanted"',
        ),
        ("", ""),
    ],
)
def test_normalize_issue_query_quotes_labels_and_swaps_pushed_for_updated(raw, expected):
    assert normalize_issue_query(raw) == expected
    assert normalize_issue_query(expected) == expected  # idempotent


def test_fallback_queries_never_use_pushed_or_unquoted_labels():
    now = datetime(2026, 12, 24, tzinfo=timezone.utc)
    plan = fallback_query_plan(Profile(skills=["Python"], niche="CLI tools"), now=now)
    assert plan.github_queries
    for query in plan.github_queries:
        assert "updated:>2026-11-24" in query
        assert "pushed:" not in query
        assert 'label:"good first issue"' in query or 'label:"help wanted"' in query
        assert "label:good first issue" not in query
        assert "label:help wanted" not in query
