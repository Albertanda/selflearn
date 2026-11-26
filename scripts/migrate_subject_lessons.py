#!/usr/bin/env python3
"""Explicit lesson-group migration: dry-run, apply, or conditional rollback.

The home and subject must both be explicit. Reading the application or running
this script with dry-run never initializes lesson groups. No source recording
or transcript is copied, rewritten, or removed by a migration.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import uuid


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for command in ("dry-run", "apply", "rollback"):
        sub = commands.add_parser(command)
        sub.add_argument("--home", type=Path, required=True)
        sub.add_argument("--subject-id", required=True)
        if command != "dry-run":
            sub.add_argument("--expected-revision", required=True,
                             help="collection revision from a fresh dry-run")
            sub.add_argument("--request-id", default=None,
                             help="reuse the same UUID to retry a command")
        if command == "rollback":
            sub.add_argument("--migration-id", required=True)
    args = parser.parse_args(argv)
    if not args.home.is_dir():
        parser.error("--home must point to an existing application home")
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    from deeptutor.multi_user.models import CurrentUser, UserScope, LOCAL_ADMIN_ID, LOCAL_ADMIN_USERNAME
    from deeptutor.multi_user.paths import user_context
    from deeptutor.subjects import lessons, store
    from deeptutor.subjects.workbench_errors import WorkbenchError

    request_id = getattr(args, "request_id", None) or str(uuid.uuid4())
    try:
        # Pin the scope itself: changing an env var alone cannot invalidate
        # already-imported path services when main() is called in-process.
        scope = UserScope(kind="admin", user_id=LOCAL_ADMIN_ID, root=args.home.resolve() / "data")
        user = CurrentUser(id=LOCAL_ADMIN_ID, username=LOCAL_ADMIN_USERNAME, role="admin", scope=scope)
        with user_context(user):
            registry_root = store.current_subject_paths().get_workspace_dir() / store.SUBJECTS_ROOT_NAME
            if (not registry_root.is_dir() or not store.is_valid_subject_id(args.subject_id)
                    or store.get_subject(args.subject_id) is None):
                print(json.dumps({"ok": False, "message": "指定的应用目录中没有这个科目。"}, ensure_ascii=False), file=sys.stderr)
                return 2
            if args.command == "dry-run":
                result = lessons.migration_preview(args.subject_id)
            elif args.command == "apply":
                result = lessons.apply_migration(args.subject_id, request_id=request_id,
                                                 expected_revision=args.expected_revision)
            else:
                result = lessons.rollback_migration(args.subject_id, request_id=request_id,
                    expected_revision=args.expected_revision, migration_id=args.migration_id)
    except WorkbenchError as exc:
        print(json.dumps({"ok": False, "request_id": request_id, **exc.public()}, ensure_ascii=False), file=sys.stderr)
        return 2
    except Exception:
        print(json.dumps({"ok": False, "request_id": request_id,
                          "message": "迁移未完成；请保留请求编号，检查科目状态后重试。"}, ensure_ascii=False), file=sys.stderr)
        return 2
    print(json.dumps({"ok": True, **result}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
