"""Render database-scoped grants for independently owned TraceMind roles."""

import re

QUERY_WRITES = {
    "tm_conversations",
    "tm_turns",
    "tm_messages",
    "tm_turn_events",
    "tm_memories",
    "tm_memory_settings",
    "tm_knowledge_feedback",
    "tm_handoffs",
    "tm_handoff_events",
    "tm_security_audit",
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
}
KNOWLEDGE_WRITES = {
    "tm_accounts",
    "tm_auth_sessions",
    "tm_security_audit",
    "tm_knowledge_bases",
    "tm_knowledge_members",
    "tm_knowledge_sources",
    "tm_knowledge_versions",
    "tm_knowledge_releases",
    "tm_knowledge_feedback",
    "tm_processing_jobs",
    "tm_documents",
    "tm_ingest_jobs",
}
WORKER_WRITES = {
    "tm_graph_extraction_units",
    "tm_graph_snapshots",
    "tm_graph_entities",
    "tm_graph_assertions",
    "tm_graph_quality_reports",
    "tm_processing_jobs",
    "tm_processing_artifacts",
    "tm_ingest_jobs",
    "tm_documents",
    "tm_chunks",
}


def grants(database, username, role, tables):
    """Grant no DDL, cross-schema access or GRANT OPTION to runtime accounts."""
    if not re.fullmatch(r"tracemind_[a-z0-9_]+", database) or not re.fullmatch(
        r"tm_[a-z0-9_]{1,28}", username
    ):
        raise ValueError("Use validated dedicated database and account names")
    writes = {
        "query": QUERY_WRITES,
        "knowledge": KNOWLEDGE_WRITES,
        "worker": WORKER_WRITES,
    }[role]
    target = "'" + username + "'@'%'"
    statements = []
    # MySQL 8.0 requires this privilege for SELECT ... FOR UPDATE on tables
    # where the runtime intentionally has no UPDATE/DELETE content privilege.
    statements.append(f"GRANT LOCK TABLES ON `{database}`.* TO {target}")
    for table in sorted(tables):
        if not re.fullmatch(r"[a-z_]+", table):
            raise ValueError("Invalid table")
        privileges = "SELECT, INSERT, UPDATE, DELETE" if table in writes else "SELECT"
        statements.append(f"GRANT {privileges} ON `{database}`.`{table}` TO {target}")
    if role == "worker":
        statements.append(
            f"GRANT UPDATE (job_id) ON `{database}`.tm_knowledge_sources TO {target}"
        )
        statements.append(
            f"GRANT UPDATE (sources, `check`, manifest, manifest_hash, manifest_revision, review_note, reviewer_id, review_manifest_hash, reviewed_at) ON `{database}`.tm_knowledge_versions TO {target}"
        )
    return statements
