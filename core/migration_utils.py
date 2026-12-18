"""Shared helpers for data migrations."""


def flush_deferred_constraints(schema_editor):
    """Run pending deferred constraint checks before later DDL in the same transaction.

    PostgreSQL creates Django foreign keys as ``DEFERRABLE INITIALLY DEFERRED``.
    Rows written by a ``RunPython`` operation therefore leave trigger events
    pending until commit, and PostgreSQL refuses DDL such as a deferred
    ``CREATE INDEX`` or ``ALTER TABLE`` while events are still pending.  Calling
    this at the end of a data function makes the Python step self-contained;
    other database backends are unaffected.
    """
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("SET CONSTRAINTS ALL IMMEDIATE")
