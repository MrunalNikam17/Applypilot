"""Delete anonymous visitor profiles inactive past VISITOR_PROFILE_TTL_DAYS."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.db.session import get_session_factory  # noqa: E402
from app.profile.visitor import cleanup_inactive_visitor_profiles  # noqa: E402


def main() -> None:
    with get_session_factory()() as db:
        deleted = cleanup_inactive_visitor_profiles(db)
    print(f"Deleted {deleted} inactive visitor profile(s).")


if __name__ == "__main__":
    main()
