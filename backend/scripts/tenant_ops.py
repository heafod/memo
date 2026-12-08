#!/usr/bin/env python
"""租户运维 CLI：删除/purge 仅此入口 + 双人复核；停用/恢复/对账同入口。

用法（backend 目录）::

    python scripts/tenant_ops.py delete --tenant <slug|uuid> --operator alice --reviewer bob --apply
    python scripts/tenant_ops.py purge  --tenant <slug|uuid> --operator alice --reviewer bob --apply
    python scripts/tenant_ops.py abandon --tenant <slug|uuid> --operator alice --reviewer bob --apply
    python scripts/tenant_ops.py disable --tenant <slug|uuid> --operator alice --apply
    python scripts/tenant_ops.py reconcile [--apply] [--revoke-orphans]

不带 ``--apply`` 时只打印计划，不写库。``abandon`` 仅清理失败/超时的
``provisioning`` 租户（双人复核 + 审计），用于开通崩溃窗口兜底。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app.control import lifecycle  # noqa: E402


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="租户生命周期运维 CLI（双人复核）")
    sub = parser.add_subparsers(dest="action", required=True)
    for action in ("disable", "enable", "delete", "restore", "purge", "abandon"):
        child = sub.add_parser(action)
        child.add_argument("--tenant", "--tenant-id", dest="tenant", required=True)
        child.add_argument("--operator", default="ops-cli")
        child.add_argument("--reviewer", default=None)
        child.add_argument("--apply", action="store_true")
        child.add_argument("--export-dir", type=Path, default=None)
    reconcile = sub.add_parser("reconcile")
    reconcile.add_argument("--apply", action="store_true")
    reconcile.add_argument("--revoke-orphans", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.action == "reconcile":
            anomalies = lifecycle.reconcile_memberships(
                revoke_orphans=args.apply and args.revoke_orphans
            )
            print(
                json.dumps(
                    {"count": len(anomalies), "anomalies": anomalies},
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0 if not anomalies else 1

        tenant = lifecycle.find_tenant(args.tenant)
        print(f"目标租户：{tenant.slug} ({tenant.id}) 当前状态={tenant.status}")
        if not args.apply:
            print("仅计划模式：未写库（加 --apply 执行）")
            return 0

        if args.action == "disable":
            result = lifecycle.disable_tenant(tenant.id, operator=args.operator)
        elif args.action == "enable":
            result = lifecycle.enable_tenant(tenant.id, operator=args.operator)
        elif args.action == "restore":
            result = lifecycle.restore_tenant(
                tenant.id, operator=args.operator, reviewer=args.reviewer
            )
        elif args.action == "delete":
            result = lifecycle.delete_tenant(
                tenant.id, operator=args.operator, reviewer=args.reviewer
            )
        elif args.action == "abandon":
            outcome = lifecycle.abandon_tenant(
                tenant.id, operator=args.operator, reviewer=args.reviewer
            )
            print(json.dumps(outcome, ensure_ascii=False, indent=2))
            return 0
        else:
            outcome = lifecycle.purge_tenant(
                tenant.id,
                operator=args.operator,
                reviewer=args.reviewer,
                export_dir=args.export_dir,
            )
            print(json.dumps(outcome, ensure_ascii=False, indent=2))
            return 0
        print(f"完成：{result.slug} 状态={result.status}")
        return 0
    except lifecycle.TenantLifecycleError as exc:
        print(f"拒绝：{exc.message}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
