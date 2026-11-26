#!/usr/bin/env python3
"""Explicit CLI for the synthetic/historical subject migration tool.

Commands are intentionally target/source explicit. No GET, startup hook, or
automatic path calls this CLI. Real user data must not be passed until a
separate execution review authorizes it.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from deeptutor.subjects.learning import migration


def _common(parser: argparse.ArgumentParser, *, source: bool = True) -> None:
    if source:
        parser.add_argument("--source", required=True, type=Path, help="explicit legacy JSON snapshot")
    parser.add_argument("--target", required=True, type=Path, help="explicit subject directory")
    parser.add_argument("--subject-id", required=True)
    parser.add_argument("--owner", required=True)


def _print(value: dict) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("dry-run", help="validate and print projected counts; no writes")
    _common(p)
    p = sub.add_parser("backup", help="write a manual backup; do not activate")
    _common(p)
    p = sub.add_parser("execute", help="backup, journal, and atomically activate")
    _common(p)
    p.add_argument("--confirm", action="store_true", required=False)
    p = sub.add_parser("status", help="read journal and current state; no writes")
    _common(p, source=False)
    p = sub.add_parser("rollback", help="restore only this run if state hash still matches")
    _common(p, source=False)
    p.add_argument("--confirm", action="store_true", required=False)
    p = sub.add_parser("recover", help="finish an interrupted backed-up activation")
    _common(p, source=False)
    args = parser.parse_args(argv)
    try:
        if args.command == "dry-run":
            result = migration.dry_run(args.source, args.target, subject_id=args.subject_id, owner=args.owner)
        elif args.command == "backup":
            result = migration.backup(args.source, args.target, subject_id=args.subject_id, owner=args.owner)
        elif args.command == "execute":
            result = migration.execute(args.source, args.target, subject_id=args.subject_id, owner=args.owner, confirm=args.confirm)
        elif args.command == "status":
            result = migration.status(None, args.target, subject_id=args.subject_id, owner=args.owner)
        elif args.command == "rollback":
            result = migration.rollback(args.target, subject_id=args.subject_id, owner=args.owner, confirm=args.confirm)
        elif args.command == "recover":
            result = migration.recover(args.target, subject_id=args.subject_id, owner=args.owner)
        else:  # pragma: no cover - argparse enforces choices
            raise migration.MigrationError("UNKNOWN_COMMAND")
    except migration.MigrationError as exc:
        print(json.dumps({"ok": False, "code": exc.code, "message": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    except Exception:
        print(json.dumps({"ok": False, "code": "UNEXPECTED_ERROR", "message": "migration failed safely"}, ensure_ascii=False), file=sys.stderr)
        return 2
    _print({"ok": True, **result})
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
