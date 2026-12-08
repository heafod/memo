"""AC-22/24：迁移幂等与「非 default 租户中止」契约。"""

from __future__ import annotations

import hashlib
import json
import uuid
from pathlib import Path

from sqlalchemy import Engine, inspect, text

from app.models import Member, Project, User
from app.tenancy import TenantSession
from tests.ac_support import isolated_pair, run_python, subprocess_env

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
ABORT_FILE = REPO_ROOT / "migration-abort.json"


def _alembic(pair, config: str, revision: str) -> None:
    result = run_python(
        ["-m", "alembic", "-c", config, "upgrade", revision],
        env=subprocess_env(pair),
    )
    assert result.returncode == 0, result.stderr


def _schema(engine: Engine) -> dict[str, object]:
    inspector = inspect(engine)
    snapshot: dict[str, object] = {}
    for table in sorted(inspector.get_table_names()):
        snapshot[table] = {
            "columns": [
                (column["name"], str(column["type"]), column["nullable"])
                for column in inspector.get_columns(table)
            ],
            "pk": inspector.get_pk_constraint(table),
            "indexes": sorted(
                (
                    index["name"],
                    tuple(index["column_names"]),
                    bool(index.get("unique")),
                )
                for index in inspector.get_indexes(table)
            ),
            "unique": sorted(
                (row["name"], tuple(row["column_names"]))
                for row in inspector.get_unique_constraints(table)
            ),
            "fks": sorted(
                (
                    row["name"],
                    tuple(row["constrained_columns"]),
                    row["referred_table"],
                    tuple(row["referred_columns"]),
                )
                for row in inspector.get_foreign_keys(table)
            ),
        }
    return snapshot


def _pk_digest(engine: Engine) -> dict[str, str]:
    """按 spec AC-22：每表按主键/复合主键排序后取主键列表做 SHA256。"""
    inspector = inspect(engine)
    hashes: dict[str, str] = {}
    with engine.connect() as connection:
        for table in sorted(inspector.get_table_names()):
            pk = inspector.get_pk_constraint(table)["constrained_columns"]
            if pk:
                selected = ", ".join(f"`{column}`" for column in pk)
                order = selected
            else:
                selected = "1"
                order = "1"
            rows = connection.execute(
                text(f"SELECT {selected} FROM `{table}` ORDER BY {order}")
            ).all()
            payload = [tuple(str(value) for value in row) for row in rows]
            hashes[table] = hashlib.sha256(
                json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()
    return hashes


def _row_counts(engine: Engine) -> dict[str, int]:
    inspector = inspect(engine)
    with engine.connect() as connection:
        return {
            table: int(
                connection.execute(text(f"SELECT COUNT(*) FROM `{table}`")).scalar_one()
            )
            for table in sorted(inspector.get_table_names())
        }


def _time_digest(engine: Engine) -> dict[str, str]:
    inspector = inspect(engine)
    digest: dict[str, str] = {}
    with engine.connect() as connection:
        for table in sorted(inspector.get_table_names()):
            columns = {column["name"] for column in inspector.get_columns(table)}
            selected = [column for column in ("created_at", "updated_at") if column in columns]
            if not selected:
                continue
            pk = inspector.get_pk_constraint(table)["constrained_columns"]
            order = ", ".join(f"`{column}`" for column in pk) if pk else "1"
            rows = connection.execute(
                text(
                    f"SELECT {', '.join(f'`{column}`' for column in selected)} "
                    f"FROM `{table}` ORDER BY {order}"
                )
            ).all()
            payload = [tuple(str(value) for value in row) for row in rows]
            digest[table] = hashlib.sha256(
                json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()
            ).hexdigest()
    return digest


def test_migration_aborts_on_non_default_tenant() -> None:
    ABORT_FILE.unlink(missing_ok=True)
    with isolated_pair("memo_abort") as pair:
        _alembic(pair, "alembic_control.ini", "c20261207")
        _alembic(pair, "alembic.ini", "m20261207")
        with pair.control_engine.connect() as connection:
            connection.execute(
                text(
                    "INSERT INTO tenant (id, slug, name, db_name, status, "
                    "schema_version, created_at) VALUES "
                    "(:id, 'other', 'Other', 'other_db', 'active', 'head', NOW(6))"
                ),
                {"id": str(uuid.uuid4())},
            )
            connection.commit()
        business_schema = _schema(pair.business_engine)
        control_schema = _schema(pair.control_engine)

        result = run_python(
            ["scripts/migrate_rowlevel.py", "--apply"], env=subprocess_env(pair)
        )
        assert result.returncode == 3, (result.stdout, result.stderr)
        assert ABORT_FILE.exists()
        payload = json.loads(ABORT_FILE.read_text(encoding="utf-8"))
        assert set(payload) == {
            "tenant_id",
            "slug",
            "stage",
            "detected_at",
            "message",
        }
        assert payload["slug"] == "other" and payload["stage"] == "precheck"

        assert _schema(pair.business_engine) == business_schema
        assert _schema(pair.control_engine) == control_schema
        with pair.control_engine.connect() as connection:
            version = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            db_names = {
                row[0]
                for row in connection.execute(
                    text(
                        "SELECT COLUMN_NAME FROM information_schema.COLUMNS "
                        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'tenant'"
                    )
                )
            }
        assert version == "c20261207"
        assert "db_name" in db_names

        ABORT_FILE.write_text("stale", encoding="utf-8")
        again = run_python(
            ["scripts/migrate_rowlevel.py", "--apply"], env=subprocess_env(pair)
        )
        assert again.returncode == 3
        json.loads(ABORT_FILE.read_text(encoding="utf-8"))

        with pair.control_engine.connect() as connection:
            connection.execute(text("DELETE FROM tenant WHERE slug = 'other'"))
            connection.commit()
        success = run_python(
            ["scripts/migrate_rowlevel.py", "--apply"], env=subprocess_env(pair)
        )
        assert success.returncode == 0, success.stderr
        assert not ABORT_FILE.exists()
        with pair.control_engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT COUNT(*) FROM tenant WHERE slug = 'default'")
                ).scalar_one()
                == 1
            )
        columns = {
            column["name"]
            for column in inspect(pair.business_engine).get_columns("project")
        }
        assert "tenant_id" in columns


def _seed_migration_fixture(pair) -> uuid.UUID:
    tenant_id = uuid.UUID("00000000-0000-0000-0000-000000000001")
    user_id = uuid.uuid4()
    member_id = uuid.uuid4()
    with pair.control_engine.connect() as connection:
        connection.execute(
            text(
                "INSERT INTO platform_user "
                "(id, username, hashed_password, is_platform_admin, session_version, status) "
                "VALUES (:id, :username, 'x', 0, 1, 'active')"
            ),
            {"id": str(user_id), "username": f"mig-{user_id.hex[:8]}@example.com"},
        )
        connection.execute(
            text(
                "INSERT INTO tenant_membership "
                "(user_id, tenant_id, member_id, role, status, membership_version) "
                "VALUES (:uid, :tid, :mid, 'Owner', 'active', 1)"
            ),
            {"uid": str(user_id), "tid": str(tenant_id), "mid": str(member_id)},
        )
        connection.commit()
    with TenantSession(pair.business_engine, tenant_id=tenant_id) as session:
        session.add(
            User(
                id=user_id,
                username=f"mig-{user_id.hex[:8]}@example.com",
                hashed_password="x",
            )
        )
        session.add(
            Member(
                id=member_id,
                name="Mig",
                email=f"mig-{user_id.hex[:8]}@example.com",
                role="Owner",
            )
        )
        session.add(Project(key="MIG1", name="Migration"))
        session.commit()
    return tenant_id


def test_migration_is_idempotent() -> None:
    ABORT_FILE.unlink(missing_ok=True)
    with isolated_pair("memo_idem") as pair:
        first = run_python(
            ["scripts/migrate_rowlevel.py", "--apply"], env=subprocess_env(pair)
        )
        assert first.returncode == 0, first.stderr
        _seed_migration_fixture(pair)

        business_pk = _pk_digest(pair.business_engine)
        control_pk = _pk_digest(pair.control_engine)
        business_counts = _row_counts(pair.business_engine)
        control_counts = _row_counts(pair.control_engine)
        business_times = _time_digest(pair.business_engine)
        control_times = _time_digest(pair.control_engine)
        business_schema = _schema(pair.business_engine)
        control_schema = _schema(pair.control_engine)

        second = run_python(
            ["scripts/migrate_rowlevel.py", "--apply"], env=subprocess_env(pair)
        )
        assert second.returncode == 0, second.stderr
        assert _pk_digest(pair.business_engine) == business_pk
        assert _pk_digest(pair.control_engine) == control_pk
        assert _row_counts(pair.business_engine) == business_counts
        assert _row_counts(pair.control_engine) == control_counts
        assert _time_digest(pair.business_engine) == business_times
        assert _time_digest(pair.control_engine) == control_times
        assert _schema(pair.business_engine) == business_schema
        assert _schema(pair.control_engine) == control_schema

        anomaly_file = (
            REPO_ROOT / ".tmp" / "rowlevel-backup" / "migration-owner-anomalies.json"
        )
        assert anomaly_file.exists()
        anomalies = json.loads(anomaly_file.read_text())
        assert anomalies["count"] == 0, anomalies


LEGACY_TABLES = (
    "team",
    "member",
    "project",
    "task",
    "subtask",
    "comment",
    "activity",
    "notif",
    "file",
    "event",
    "saved_view",
    "preference",
    "project_member_link",
    "task_dep_link",
    "task_subtask_link",
    "project_creation_intent",
)


def _seed_legacy(pair) -> dict[str, uuid.UUID]:
    """在旧 schema（m20261207/c20261207）写入 16 表存量数据。"""
    from datetime import UTC, date, datetime

    from app.tenancy.constants import DEFAULT_TENANT_ID

    now = datetime.now(UTC).replace(tzinfo=None)
    ids = {
        "user": uuid.uuid4(),
        "team": uuid.uuid4(),
        "member": uuid.uuid4(),
        "project": uuid.uuid4(),
        "task": uuid.uuid4(),
        "task2": uuid.uuid4(),
        "subtask": uuid.uuid4(),
        "comment": uuid.uuid4(),
        "activity": uuid.uuid4(),
        "notif": uuid.uuid4(),
        "file": uuid.uuid4(),
        "event": uuid.uuid4(),
        "view": uuid.uuid4(),
        "preference": uuid.uuid4(),
        "nonce": uuid.uuid4(),
    }
    with pair.control_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO platform_user "
                "(id, username, hashed_password, is_platform_admin, session_version, status) "
                "VALUES (:id, :username, 'x', 0, 1, 'active')"
            ),
            {"id": str(ids["user"]), "username": "legacy@example.com"},
        )
        connection.execute(
            text(
                "INSERT INTO tenant (id, slug, name, db_name, status, schema_version, created_at) "
                "VALUES (:id, 'default', 'Default', 'legacy_db', 'active', 'head', :now)"
            ),
            {"id": str(DEFAULT_TENANT_ID), "now": now},
        )
        connection.execute(
            text(
                "INSERT INTO tenant_membership "
                "(user_id, tenant_id, member_id, role, status, membership_version) "
                "VALUES (:uid, :tid, :mid, 'Owner', 'active', 1)"
            ),
            {
                "uid": str(ids["user"]),
                "tid": str(DEFAULT_TENANT_ID),
                "mid": str(ids["member"]),
            },
        )
    with pair.business_engine.begin() as connection:
        connection.execute(
            text("INSERT INTO team (id, name, `desc`) VALUES (:id, 'Legacy', '')"),
            {"id": str(ids["team"])},
        )
        connection.execute(
            text(
                "INSERT INTO member "
                "(id, name, email, role, team_id, title, avatar_color, status, timezone) "
                "VALUES (:id, 'Legacy', 'legacy@example.com', 'Owner', :team, '', '#fff', 'active', '')"
            ),
            {"id": str(ids["member"]), "team": str(ids["team"])},
        )
        connection.execute(
            text(
                "INSERT INTO user (id, username, hashed_password, owner_member_id) "
                "VALUES (:id, 'legacy@example.com', 'x', :member)"
            ),
            {"id": str(ids["user"]), "member": str(ids["member"])},
        )
        connection.execute(
            text(
                "INSERT INTO project "
                "(id, `key`, name, status, team_id, lead_id, fav, `desc`, private, archived, `order`) "
                "VALUES (:id, 'LEG', 'Legacy', 'active', :team, :lead, 0, '', 0, 0, 0)"
            ),
            {
                "id": str(ids["project"]),
                "team": str(ids["team"]),
                "lead": str(ids["member"]),
            },
        )
        for key, task_id in (("LEG-1", ids["task"]), ("LEG-2", ids["task2"])):
            connection.execute(
                text(
                    "INSERT INTO task "
                    "(id, `key`, project_id, title, status, assignee_id, priority, `desc`, "
                    "created_at, updated_at, `order`, fav) "
                    "VALUES (:id, :key, :pid, 'Legacy task', 'todo', :member, 'none', '', "
                    ":now, :now, 0, 0)"
                ),
                {
                    "id": str(task_id),
                    "key": key,
                    "pid": str(ids["project"]),
                    "member": str(ids["member"]),
                    "now": now,
                },
            )
        connection.execute(
            text(
                "INSERT INTO subtask (id, title, done, note, assignee_id) "
                "VALUES (:id, 'Legacy subtask', 0, '', :member)"
            ),
            {"id": str(ids["subtask"]), "member": str(ids["member"])},
        )
        connection.execute(
            text(
                "INSERT INTO project_member_link (project_id, member_id) VALUES (:pid, :mid)"
            ),
            {"pid": str(ids["project"]), "mid": str(ids["member"])},
        )
        connection.execute(
            text(
                "INSERT INTO task_dep_link (task_id, depends_on_task_id) VALUES (:a, :b)"
            ),
            {"a": str(ids["task"]), "b": str(ids["task2"])},
        )
        connection.execute(
            text(
                "INSERT INTO task_subtask_link (parent_task_id, subtask_id, `order`) "
                "VALUES (:pid, :sid, 1)"
            ),
            {"pid": str(ids["task"]), "sid": str(ids["subtask"])},
        )
        connection.execute(
            text(
                "INSERT INTO comment (id, task_id, by_id, `at`, text) "
                "VALUES (:id, :task, :member, :now, 'legacy')"
            ),
            {
                "id": str(ids["comment"]),
                "task": str(ids["task"]),
                "member": str(ids["member"]),
                "now": now,
            },
        )
        connection.execute(
            text(
                "INSERT INTO activity (id, by_id, verb, task_id, project_id, `at`, extra) "
                "VALUES (:id, :member, 'created', :task, :pid, :now, '')"
            ),
            {
                "id": str(ids["activity"]),
                "member": str(ids["member"]),
                "task": str(ids["task"]),
                "pid": str(ids["project"]),
                "now": now,
            },
        )
        connection.execute(
            text(
                "INSERT INTO notif "
                "(id, type, by_id, task_id, project_id, member_id, text, snippet, `at`, `read`) "
                "VALUES (:id, 'assign', :member, :task, :pid, :member, 'legacy', '', :now, 0)"
            ),
            {
                "id": str(ids["notif"]),
                "member": str(ids["member"]),
                "task": str(ids["task"]),
                "pid": str(ids["project"]),
                "now": now,
            },
        )
        connection.execute(
            text(
                "INSERT INTO file (id, project_id, task_id, name, type, size_bytes, by_id, `at`) "
                "VALUES (:id, :pid, :task, 'legacy.txt', 'doc', 1, :member, :now)"
            ),
            {
                "id": str(ids["file"]),
                "pid": str(ids["project"]),
                "task": str(ids["task"]),
                "member": str(ids["member"]),
                "now": now,
            },
        )
        connection.execute(
            text(
                "INSERT INTO event (id, title, `date`, project_id) "
                "VALUES (:id, 'Legacy', :date, :pid)"
            ),
            {"id": str(ids["event"]), "date": date(2026, 12, 20), "pid": str(ids["project"])},
        )
        connection.execute(
            text(
                "INSERT INTO saved_view (id, project_id, name, layout) "
                "VALUES (:id, :pid, 'Legacy', 'list')"
            ),
            {"id": str(ids["view"]), "pid": str(ids["project"])},
        )
        connection.execute(
            text("INSERT INTO preference (id, user_id, data) VALUES (:id, :uid, :data)"),
            {"id": str(ids["preference"]), "uid": str(ids["user"]), "data": "{}"},
        )
        connection.execute(
            text(
                "INSERT INTO project_creation_intent "
                "(user_id, nonce, request, resolved, state, original_project_id, project_id, "
                "automatic_order_attempted, created_at, updated_at) "
                "VALUES (:uid, :nonce, '{}', '{}', 'succeeded', :pid, :pid, 0, :now, :now)"
            ),
            {
                "uid": str(ids["user"]),
                "nonce": str(ids["nonce"]),
                "pid": str(ids["project"]),
                "now": now,
            },
        )
    return ids


def _tenant_counts(engine: Engine) -> dict[str, int]:
    with engine.connect() as connection:
        return {
            table: int(
                connection.execute(text(f"SELECT COUNT(*) FROM `{table}`")).scalar_one()
            )
            for table in LEGACY_TABLES
        }


def test_migration_backfills_default_tenant_counts() -> None:
    """AC-2：迁移前 seed 存量，迁移后逐表 count 不变，默认租户初始化完整。"""
    from app.tenancy.constants import BUILTIN_ROLES, DEFAULT_TENANT_ID

    ABORT_FILE.unlink(missing_ok=True)
    with isolated_pair("memo_backfill") as pair:
        _alembic(pair, "alembic_control.ini", "c20261207")
        _alembic(pair, "alembic.ini", "m20261207")
        _seed_legacy(pair)
        before = _tenant_counts(pair.business_engine)
        with pair.control_engine.connect() as connection:
            membership_before = connection.execute(
                text("SELECT COUNT(*) FROM tenant_membership")
            ).scalar_one()

        result = run_python(
            ["scripts/migrate_rowlevel.py", "--apply"], env=subprocess_env(pair)
        )
        assert result.returncode == 0, (result.stdout, result.stderr)

        after = _tenant_counts(pair.business_engine)
        assert after == before, (before, after)
        with pair.control_engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT COUNT(*) FROM tenant_membership")
                ).scalar_one()
                == membership_before
            )
            tenant = connection.execute(
                text(
                    "SELECT slug, name, status, current_step, retention_days "
                    "FROM tenant WHERE slug = 'default'"
                )
            ).one()
            assert tenant[0] == "default"
            assert tenant[1]
            assert tenant[2] == "active"
            assert tenant[3] is None
            assert tenant[4] == 30
            roles = {
                row[0]
                for row in connection.execute(
                    text("SELECT role FROM tenant_role WHERE tenant_id = :tid"),
                    {"tid": str(DEFAULT_TENANT_ID)},
                )
            }
            assert roles == set(BUILTIN_ROLES)
            value = connection.execute(
                text(
                    "SELECT value FROM tenant_setting "
                    "WHERE tenant_id = :tid AND `key` = 'workspace'"
                ),
                {"tid": str(DEFAULT_TENANT_ID)},
            ).scalar_one()
            setting = json.loads(value) if isinstance(value, str) else value
            assert {"name", "url", "color"} <= set(setting)

        with pair.business_engine.connect() as connection:
            for table in LEGACY_TABLES:
                nulls = connection.execute(
                    text(f"SELECT COUNT(*) FROM `{table}` WHERE tenant_id IS NULL")
                ).scalar_one()
                assert nulls == 0, table
