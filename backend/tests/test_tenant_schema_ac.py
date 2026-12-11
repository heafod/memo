"""AC-1/2/3/20/21：行级隔离 schema、全局 user、控制库与默认租户种子。"""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.control.db import control_engine
from app.control.lifecycle import reconcile_memberships
from app.core.db import engine
from app.tenancy.constants import BUILTIN_ROLES, TENANT_TABLE_NAMES

NEW_UNIQUES = {
    "uq_member_tenant_email": ("member", ("tenant_id", "email")),
    "uq_project_tenant_key": ("project", ("tenant_id", "key")),
    "uq_task_tenant_key": ("task", ("tenant_id", "key")),
    "uq_preference_tenant_user": ("preference", ("tenant_id", "user_id")),
    "uq_notif_tenant_type_task_member": (
        "notif",
        ("tenant_id", "type", "task_id", "member_id"),
    ),
    "uq_task_subtask_link_tenant_subtask": (
        "task_subtask_link",
        ("tenant_id", "subtask_id"),
    ),
}

COMPOSITE_FKS = (
    ("fk_task_tenant_project", "task", "project", ("tenant_id", "project_id")),
    ("fk_comment_tenant_task", "comment", "task", ("tenant_id", "task_id")),
    ("fk_activity_tenant_project", "activity", "project", ("tenant_id", "project_id")),
    ("fk_notif_tenant_member", "notif", "member", ("tenant_id", "member_id")),
    ("fk_file_tenant_project", "file", "project", ("tenant_id", "project_id")),
    (
        "fk_saved_view_tenant_project",
        "saved_view",
        "project",
        ("tenant_id", "project_id"),
    ),
    (
        "fk_project_member_link_tenant_project",
        "project_member_link",
        "project",
        ("tenant_id", "project_id"),
    ),
    (
        "fk_project_member_link_tenant_member",
        "project_member_link",
        "member",
        ("tenant_id", "member_id"),
    ),
    (
        "fk_task_dep_link_tenant_task",
        "task_dep_link",
        "task",
        ("tenant_id", "task_id"),
    ),
    (
        "fk_task_dep_link_tenant_dep",
        "task_dep_link",
        "task",
        ("tenant_id", "depends_on_task_id"),
    ),
    (
        "fk_task_subtask_link_tenant_parent",
        "task_subtask_link",
        "task",
        ("tenant_id", "parent_task_id"),
    ),
    (
        "fk_task_subtask_link_tenant_subtask",
        "task_subtask_link",
        "subtask",
        ("tenant_id", "subtask_id"),
    ),
)

TENANT_COLUMN_FKS = (
    ("fk_member_tenant_team", "member", "team", "team_id"),
    ("fk_project_tenant_team", "project", "team", "team_id"),
    ("fk_project_tenant_lead", "project", "member", "lead_id"),
    ("fk_task_tenant_assignee", "task", "member", "assignee_id"),
    ("fk_subtask_tenant_assignee", "subtask", "member", "assignee_id"),
    ("fk_comment_tenant_by", "comment", "member", "by_id"),
    ("fk_activity_tenant_by", "activity", "member", "by_id"),
    ("fk_activity_tenant_task", "activity", "task", "task_id"),
    ("fk_notif_tenant_by", "notif", "member", "by_id"),
    ("fk_notif_tenant_task", "notif", "task", "task_id"),
    ("fk_notif_tenant_project", "notif", "project", "project_id"),
    ("fk_file_tenant_task", "file", "task", "task_id"),
    ("fk_file_tenant_by", "file", "member", "by_id"),
    ("fk_event_tenant_project", "event", "project", "project_id"),
    (
        "fk_project_creation_intent_tenant_project",
        "project_creation_intent",
        "project",
        "project_id",
    ),
)

TENANT_INDEX_TABLES = (
    "activity",
    "comment",
    "event",
    "file",
    "member",
    "notif",
    "preference",
    "project",
    "project_creation_intent",
    "project_member_link",
    "saved_view",
    "subtask",
    "task",
    "task_dep_link",
    "task_subtask_link",
    "team",
)

LINK_PRIMARY_KEYS = {
    "project_member_link": ("tenant_id", "project_id", "member_id"),
    "task_dep_link": ("tenant_id", "task_id", "depends_on_task_id"),
    "task_subtask_link": ("tenant_id", "parent_task_id", "subtask_id"),
    "project_creation_intent": ("tenant_id", "user_id", "nonce"),
}


def _columns(connection: Connection, schema: str, table: str) -> dict[str, str]:
    rows = connection.execute(
        text(
            "SELECT COLUMN_NAME, IS_NULLABLE FROM information_schema.COLUMNS "
            "WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :table"
        ),
        {"schema": schema, "table": table},
    ).all()
    return {str(name): str(nullable) for name, nullable in rows}


def _unique_indexes(
    connection: Connection, schema: str, table: str
) -> dict[str, tuple[str, ...]]:
    rows = connection.execute(
        text(
            "SELECT INDEX_NAME, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) "
            "FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :table AND NON_UNIQUE = 0 "
            "GROUP BY INDEX_NAME"
        ),
        {"schema": schema, "table": table},
    ).all()
    return {str(name): tuple(str(cols).split(",")) for name, cols in rows}


def _all_indexes(
    connection: Connection, schema: str, table: str
) -> dict[str, tuple[str, ...]]:
    rows = connection.execute(
        text(
            "SELECT INDEX_NAME, GROUP_CONCAT(COLUMN_NAME ORDER BY SEQ_IN_INDEX) "
            "FROM information_schema.STATISTICS "
            "WHERE TABLE_SCHEMA = :schema AND TABLE_NAME = :table "
            "GROUP BY INDEX_NAME"
        ),
        {"schema": schema, "table": table},
    ).all()
    return {str(name): tuple(str(cols).split(",")) for name, cols in rows}


def _foreign_keys(
    connection: Connection, schema: str
) -> list[tuple[str, str, str, str, str]]:
    rows = connection.execute(
        text(
            "SELECT k.CONSTRAINT_NAME, k.TABLE_NAME, k.COLUMN_NAME, "
            "k.REFERENCED_TABLE_NAME, k.REFERENCED_COLUMN_NAME "
            "FROM information_schema.KEY_COLUMN_USAGE k "
            "WHERE k.TABLE_SCHEMA = :schema AND k.REFERENCED_TABLE_NAME IS NOT NULL"
        ),
        {"schema": schema},
    ).all()
    return [tuple(str(value) for value in row) for row in rows]


def _delete_rules(connection: Connection, schema: str) -> dict[str, str]:
    rows = connection.execute(
        text(
            "SELECT CONSTRAINT_NAME, DELETE_RULE FROM information_schema.REFERENTIAL_CONSTRAINTS "
            "WHERE CONSTRAINT_SCHEMA = :schema"
        ),
        {"schema": schema},
    ).all()
    return {str(name): str(rule) for name, rule in rows}


def test_business_tables_are_tenant_scoped() -> None:
    with engine.connect() as connection:
        schema = str(connection.execute(text("SELECT DATABASE()")).scalar_one())
        for table in sorted(TENANT_TABLE_NAMES):
            columns = _columns(connection, schema, table)
            assert columns.get("tenant_id") == "NO", (table, columns)
            nulls = connection.execute(
                text(f"SELECT COUNT(*) FROM `{table}` WHERE tenant_id IS NULL")
            ).scalar_one()
            assert nulls == 0, (table, nulls)
            tenant_ids = {
                str(value)
                for value in connection.execute(
                    text(f"SELECT DISTINCT tenant_id FROM `{table}`")
                ).scalars()
            }
            if tenant_ids:
                with control_engine.connect() as control:
                    known = {
                        str(value)
                        for value in control.execute(
                            text("SELECT id FROM tenant")
                        ).scalars()
                    }
                assert tenant_ids <= known, (table, tenant_ids - known)

        for table, columns in (
            ("team", ("tenant_id", "id")),
            ("member", ("tenant_id", "id")),
            ("project", ("tenant_id", "id")),
            ("task", ("tenant_id", "id")),
            ("subtask", ("tenant_id", "id")),
            ("comment", ("tenant_id", "id")),
            ("activity", ("tenant_id", "id")),
            ("notif", ("tenant_id", "id")),
            ("file", ("tenant_id", "id")),
            ("event", ("tenant_id", "id")),
            ("saved_view", ("tenant_id", "id")),
            ("preference", ("tenant_id", "id")),
        ):
            indexes = _unique_indexes(connection, schema, table)
            assert columns in indexes.values(), (table, indexes)

        for name, (table, columns) in NEW_UNIQUES.items():
            assert columns in _unique_indexes(connection, schema, table).values(), (
                name,
                table,
                columns,
            )

        for table, columns in LINK_PRIMARY_KEYS.items():
            indexes = _unique_indexes(connection, schema, table)
            assert indexes["PRIMARY"] == columns, (table, indexes["PRIMARY"])

        for name in (
            "ix_member_email",
            "ix_project_key",
            "ix_task_key",
            "ix_preference_user_id",
        ):
            assert not connection.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.STATISTICS "
                    "WHERE TABLE_SCHEMA = :schema AND INDEX_NAME = :name"
                ),
                {"schema": schema, "name": name},
            ).scalar_one(), name
        for name in (
            "uq_notif_type_task_member",
            "uq_task_subtask_link_subtask",
        ):
            assert not connection.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS "
                    "WHERE CONSTRAINT_SCHEMA = :schema AND CONSTRAINT_NAME = :name"
                ),
                {"schema": schema, "name": name},
            ).scalar_one(), name

        fks = _foreign_keys(connection, schema)
        rules = _delete_rules(connection, schema)
        by_name: dict[str, list[tuple[str, str, str, str]]] = {}
        for name, table, column, parent, parent_column in fks:
            by_name.setdefault(name, []).append((table, column, parent, parent_column))
        for name, table, parent, columns in COMPOSITE_FKS:
            assert name in by_name, name
            assert by_name[name] == [
                (table, columns[0], parent, "tenant_id"),
                (table, columns[1], parent, "id"),
            ], (name, by_name[name])
            assert rules[name] == "CASCADE", (name, rules[name])

        for name, table, parent, column in TENANT_COLUMN_FKS:
            assert name in by_name, name
            assert by_name[name] == [
                (table, "tenant_id", parent, "tenant_id"),
                (table, column, parent, "id"),
            ], (name, by_name[name])
            assert rules[name] == "RESTRICT", (name, rules[name])

        composite_names = {item[0] for item in COMPOSITE_FKS} | {
            item[0] for item in TENANT_COLUMN_FKS
        }
        assert len(composite_names) == 27
        tenant_scoped_single = {
            (table, column)
            for name, table, column, _parent, _parent_column in fks
            if name not in composite_names
            and (table, column)
            in {
                ("member", "team_id"),
                ("project", "team_id"),
                ("project", "lead_id"),
                ("task", "assignee_id"),
                ("subtask", "assignee_id"),
                ("comment", "by_id"),
                ("activity", "by_id"),
                ("activity", "task_id"),
                ("notif", "by_id"),
                ("notif", "task_id"),
                ("notif", "project_id"),
                ("file", "task_id"),
                ("file", "by_id"),
                ("event", "project_id"),
                ("project_creation_intent", "project_id"),
            }
        }
        assert tenant_scoped_single == set()
        preference_fks = [
            (table, column, parent, parent_column)
            for name, table, column, parent, parent_column in fks
            if table == "preference" and name not in composite_names
        ]
        assert preference_fks == [("preference", "user_id", "user", "id")]

        for table in TENANT_INDEX_TABLES:
            index_names = _all_indexes(connection, schema, table)
            assert f"ix_{table}_tenant_id" not in index_names, table
        for _name, table, _parent, column in TENANT_COLUMN_FKS:
            index_names = _all_indexes(connection, schema, table)
            assert ("tenant_id", column) in index_names.values(), (table, column)


def test_global_user_and_control_schema() -> None:
    with engine.connect() as connection:
        business_schema = str(
            connection.execute(text("SELECT DATABASE()")).scalar_one()
        )
        user_columns = _columns(connection, business_schema, "user")
        assert user_columns.get("username") == "NO"
        assert "owner_member_id" not in user_columns
        assert not {"tenant_id", "is_platform_admin", "tenant_slug"} & set(user_columns)
        username_indexes = _unique_indexes(connection, business_schema, "user")
        assert ("username",) in username_indexes.values()
        assert "tenant_id" not in _columns(
            connection, business_schema, "assist_model_config"
        )

    with control_engine.connect() as connection:
        schema = str(connection.execute(text("SELECT DATABASE()")).scalar_one())
        tables = {
            str(name)
            for name in connection.execute(
                text(
                    "SELECT TABLE_NAME FROM information_schema.TABLES "
                    "WHERE TABLE_SCHEMA = :schema"
                ),
                {"schema": schema},
            ).scalars()
        }
        assert {
            "tenant",
            "tenant_membership",
            "tenant_role",
            "tenant_setting",
            "platform_user",
            "operation_ledger",
            "tenant_bypass_audit",
        } <= tables
        tenant_columns = _columns(connection, schema, "tenant")
        for dropped in ("db_name", "pending_db_name", "db_user", "db_password_enc"):
            assert dropped not in tenant_columns, dropped
        assert "schema_version" in tenant_columns
        assert tenant_columns.get("status") == "NO"

        membership_columns = _columns(connection, schema, "tenant_membership")
        assert membership_columns.get("member_id") == "NO"
        membership_indexes = _unique_indexes(connection, schema, "tenant_membership")
        assert membership_indexes["PRIMARY"] == ("user_id", "tenant_id")
        assert (
            "tenant_id",
            "member_id",
        ) in membership_indexes.values(), membership_indexes

        cross = connection.execute(
            text(
                "SELECT COUNT(*) FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA = :schema AND REFERENCED_TABLE_NAME IS NOT NULL "
                "AND REFERENCED_TABLE_SCHEMA <> :schema"
            ),
            {"schema": schema},
        ).scalar_one()
        assert cross == 0


def test_default_tenant_seed_and_membership_reconcile() -> None:
    with control_engine.connect() as connection:
        tenant = connection.execute(
            text(
                "SELECT id, slug, name, status, retention_days, schema_version "
                "FROM tenant WHERE slug = 'default'"
            )
        ).one()
        tenant_id = str(tenant[0])
        assert tenant[1:] == ("default", "Default", "active", 30, "head")
        roles = {
            str(value)
            for value in connection.execute(
                text("SELECT role FROM tenant_role WHERE tenant_id = :tid"),
                {"tid": tenant_id},
            ).scalars()
        }
        assert roles == set(BUILTIN_ROLES), roles
        setting = connection.execute(
            text(
                "SELECT value FROM tenant_setting "
                "WHERE tenant_id = :tid AND `key` = 'workspace'"
            ),
            {"tid": tenant_id},
        ).scalar_one()
        assert setting is not None

    assert reconcile_memberships() == []

    orphan_checks = {
        "task": (
            "SELECT COUNT(*) FROM task t LEFT JOIN project p "
            "ON p.tenant_id = t.tenant_id AND p.id = t.project_id "
            "WHERE t.project_id IS NOT NULL AND p.id IS NULL"
        ),
        "comment": (
            "SELECT COUNT(*) FROM comment c LEFT JOIN task t "
            "ON t.tenant_id = c.tenant_id AND t.id = c.task_id WHERE t.id IS NULL"
        ),
        "activity": (
            "SELECT COUNT(*) FROM activity a LEFT JOIN project p "
            "ON p.tenant_id = a.tenant_id AND p.id = a.project_id "
            "WHERE a.project_id IS NOT NULL AND p.id IS NULL"
        ),
        "notif": (
            "SELECT COUNT(*) FROM notif n LEFT JOIN member m "
            "ON m.tenant_id = n.tenant_id AND m.id = n.member_id WHERE m.id IS NULL"
        ),
        "file": (
            "SELECT COUNT(*) FROM file f LEFT JOIN project p "
            "ON p.tenant_id = f.tenant_id AND p.id = f.project_id "
            "WHERE f.project_id IS NOT NULL AND p.id IS NULL"
        ),
        "saved_view": (
            "SELECT COUNT(*) FROM saved_view v LEFT JOIN project p "
            "ON p.tenant_id = v.tenant_id AND p.id = v.project_id "
            "WHERE v.project_id IS NOT NULL AND p.id IS NULL"
        ),
        "project_member_link": (
            "SELECT COUNT(*) FROM project_member_link l LEFT JOIN project p "
            "ON p.tenant_id = l.tenant_id AND p.id = l.project_id WHERE p.id IS NULL"
        ),
        "task_dep_link": (
            "SELECT COUNT(*) FROM task_dep_link l LEFT JOIN task t "
            "ON t.tenant_id = l.tenant_id AND t.id = l.task_id WHERE t.id IS NULL"
        ),
        "task_subtask_link": (
            "SELECT COUNT(*) FROM task_subtask_link l LEFT JOIN subtask s "
            "ON s.tenant_id = l.tenant_id AND s.id = l.subtask_id WHERE s.id IS NULL"
        ),
    }
    with engine.connect() as connection:
        for table, sql in orphan_checks.items():
            assert connection.execute(text(sql)).scalar_one() == 0, table


def test_no_cross_database_foreign_keys() -> None:
    with engine.connect() as connection:
        business_schema = str(
            connection.execute(text("SELECT DATABASE()")).scalar_one()
        )
        rows = connection.execute(
            text(
                "SELECT CONSTRAINT_NAME, REFERENCED_TABLE_SCHEMA "
                "FROM information_schema.KEY_COLUMN_USAGE "
                "WHERE TABLE_SCHEMA = :schema AND REFERENCED_TABLE_NAME IS NOT NULL"
            ),
            {"schema": business_schema},
        ).all()
        assert {str(schema) for _name, schema in rows} == {business_schema}
