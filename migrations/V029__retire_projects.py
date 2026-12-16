"""Retire project metadata while preserving sessions and their transcripts."""

from yoyo import step

__depends__ = {"V028__activity_inbox_and_diff_notes"}


def apply_step(conn):
    cur = conn.cursor()
    cur.execute("PRAGMA table_info(sessions)")
    if any(row[1] == "project_id" for row in cur.fetchall()):
        cur.execute("DROP INDEX IF EXISTS idx_sessions_project")
        cur.execute("DROP INDEX IF EXISTS ix_sessions_project_id")
        cur.execute("ALTER TABLE sessions DROP COLUMN project_id")
    cur.execute("DROP TABLE IF EXISTS projects")


steps = [step(apply_step)]
