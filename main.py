"""Run one BotPilot synchronization or preview with --dry-run."""

import argparse
import os
import sys

from src.config import load_config
from src.sync_service import sync, write_report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Preview without uploads or deletions")
    args = parser.parse_args(argv)
    try:
        # Only an API_KEY-only real run opts into first-use store discovery.
        bootstrap = (not args.dry_run and bool(os.getenv("API_KEY", "").strip())
                     and not os.getenv("GEMINI_API_KEY", "").strip())
        config = load_config(setup=bootstrap)
    except Exception:
        print("Invalid BotPilot configuration", file=sys.stderr)
        return 1
    report = sync(config, dry_run=args.dry_run)
    try:
        path = write_report(report)
    except OSError:
        print("Could not write synchronization report", file=sys.stderr)
        return 1
    counts = report["counts"]
    print(f"Added {counts['added']}, updated {counts['updated']}, skipped {counts['unchanged']}, "
          f"deferred {counts['deferred']}, planned {counts['planned']}, failed {counts['failed']}. "
          f"Report {path}")
    if not report["success"]:
        print(report["error"] or "Unresolved synchronization errors", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
