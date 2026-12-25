"""Normalisation helpers for GitHub issue-search queries.

GitHub's search syntax has two traps that otherwise return zero results:

* Multi-word labels must be double-quoted (``label:"good first issue"``).
  Without quotes, ``label:good first issue`` is parsed as three loose terms.
* ``pushed:`` is only valid for repository search.  Issue search tracks the
  last activity timestamp with ``updated:`` instead.
"""

from __future__ import annotations

import re

# Unquoted beginner labels emitted by a model: label:good first issue,
# label:help wanted (any casing / repeated whitespace).
_UNQUOTED_BEGINNER_LABEL_RE = re.compile(
    r"\blabel:\s*(good\s+first\s+issue|help\s+wanted)(?=[\s)]|$)",
    re.IGNORECASE,
)
# Any pushed: qualifier in an issue query (pushed:>YYYY-MM-DD, pushed:<...).
_PUSHED_QUALIFIER_RE = re.compile(r"(?<![A-Za-z0-9_])pushed:", re.IGNORECASE)


def normalize_issue_query(query: str) -> str:
    """Return ``query`` normalised for GitHub's issue search API.

    Idempotent: already-quoted labels and ``updated:`` qualifiers are left
    untouched.
    """
    text = " ".join(str(query or "").split())
    if not text:
        return ""
    text = _UNQUOTED_BEGINNER_LABEL_RE.sub(
        lambda match: 'label:"' + " ".join(match.group(1).lower().split()) + '"',
        text,
    )
    text = _PUSHED_QUALIFIER_RE.sub("updated:", text)
    return " ".join(text.split())
