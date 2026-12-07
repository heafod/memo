#!/usr/bin/env bash
# tenant #1 一次性迁移（隔离 compose 演练专用；不自动回滚）。
#
# 顺序：备份业务 user 表 → 业务库迁移 → 种子 → 控制面建库/建表并把当前
# 业务库登记为 slug=default，复制账号/成员关系，业务密码改为哨兵 "!"。
set -euo pipefail
cd "$(dirname "$0")/.."

REPO_ROOT="$(cd ../.. && pwd)"
BACKUP_DIR="${BACKUP_DIR:-$REPO_ROOT/.tmp/tenant1-migration}"
BACKUP_FILE="${BACKUP_FILE:-$BACKUP_DIR/users-$(date +%Y%m%d%H%M%S).json}"

echo "tenant #1 迁移开始：备份 → $BACKUP_FILE"
python -m app.control.migrate backup "$BACKUP_FILE"

alembic upgrade head
python -m app.initial_data
python -m app.control.bootstrap

cat <<EOF

tenant #1 迁移完成。回滚（D2：逐库备份 + 保留切换窗口，不自动回滚）：
  1. 停止 backend，确认没有新写入；
  2. python -m app.control.migrate restore $BACKUP_FILE
     （恢复 user.hashed_password / owner_member_id）
  3. 删除或禁用控制库（默认 <业务库名>_control）中的 tenant/tenant_membership；
  4. 回退到迁移前的 backend 镜像/代码并重启。
EOF
