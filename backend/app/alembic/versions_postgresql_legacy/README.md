# PostgreSQL legacy Alembic revisions

Historical revisions from the PostgreSQL era. They contain `postgresql.JSONB`,
`sa.Uuid()`, and PostgreSQL `LOCK TABLE` and **must not** be edited in place or
executed against MySQL 8.0. The active MySQL 8.0 migration chain lives in
`../versions/` and starts from a new baseline.
