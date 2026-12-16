"""Displays the request log (logs/requests.jsonl) in a readable format.

Examples:
    python3 scripts/show_log.py                      # last 20 requests
    python3 scripts/show_log.py -n 50 --user michele # last 50 for a specific user
    python3 scripts/show_log.py --errors             # only 4xx and 5xx responses
    python3 scripts/show_log.py --body               # also show the request body
"""
import argparse
import json
import sys
from collections import deque
from datetime import datetime
from pathlib import Path

DEFAULT_FILE = Path(__file__).resolve().parent.parent / "logs" / "requests.jsonl"


def read_records(path: Path):
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                yield json.loads(line)
            except ValueError:
                continue  # corrupted line (for example, an interrupted write)


def local_time(ts: str | None) -> str:
    """Converts the UTC log timestamp to your computer's local time."""
    try:
        return datetime.fromisoformat(ts).astimezone().strftime("%d/%m %H:%M:%S")
    except (TypeError, ValueError):
        return ts or "?"


def main() -> int:
    parser = argparse.ArgumentParser(description="Reads the system request log.")
    parser.add_argument("-n", "--last", type=int, default=20, help="how many requests to show (default 20)")
    parser.add_argument("--user", help="only requests for this user")
    parser.add_argument("--errors", action="store_true", help="only responses with status 400 or higher")
    parser.add_argument("--body", action="store_true", help="also show the request body")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE, help="log file (default logs/requests.jsonl)")
    args = parser.parse_args()

    if not args.file.exists():
        print(f"File not found: {args.file}")
        print("Was the system started with AUDIT_LOG_FILE and the shared logs/ directory?")
        return 1

    def keep(record: dict) -> bool:
        if args.user and record.get("user") != args.user:
            return False
        if args.errors and record.get("status", 0) < 400:
            return False
        return True

    rows = deque((r for r in read_records(args.file) if keep(r)), maxlen=args.last)
    if not rows:
        print("No requests match the filters.")
        return 0

    for r in rows:
        line = (f"{local_time(r.get('ts'))}  {r.get('user') or '-':<10} {r.get('method', '?'):<6} "
                f"{r.get('path', '?'):<42} {r.get('status', '?')}  {r.get('ms', '?')} ms")
        if r.get("intent"):
            line += f"  [{r['intent']}]"
        print(line)
        if args.body and r.get("body"):
            print(f"      {r['body']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())