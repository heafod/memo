#! /usr/bin/env bash

set -e
set -x

# 配置校验（管理员环境变量 + R12 密码策略，失败中文原因）+ 等待数据库就绪
python app/backend_pre_start.py

# 行级隔离前置保护：备份 → 非 default 租户中止（退出 3，原子写 migration-abort.json）；
# 空控制库（无 tenant 表）按无租户继续。中止时不执行任何 DDL/DML。
python scripts/migrate_rowlevel.py

# Run migrations
alembic upgrade head

# Create initial data in DB（幂等：既有管理员不覆盖密码，Owner 不重复）
python app/initial_data.py

# 控制面：建独立库/表，并把当前业务库登记为 tenant #1（幂等）
python -m app.control.bootstrap
