"""Database connections for the control plane's text/JSON record schema.

SQLite remains the local default. PostgreSQL uses explicit transactions and a
transaction-scoped advisory lock for the short read/modify/write sections that
SQLite protects with BEGIN IMMEDIATE. Inference never holds that lock.
"""

import re
import sqlite3


def is_postgres(path) -> bool:
    return str(path).startswith(("postgresql://", "postgres://"))


def connect_control_database(path):
    if is_postgres(path):
        return PostgresConnection(str(path))
    connection = sqlite3.connect(str(path), check_same_thread=False)
    connection.row_factory = sqlite3.Row
    return connection


class Record(dict):
    """Preserve the named and positional access used by sqlite3.Row callers."""

    def __getitem__(self, key):
        if isinstance(key, (int, slice)):
            return list(self.values())[key]
        return super().__getitem__(key)

    def __iter__(self):
        return iter(self.values())


class Cursor:
    def __init__(self, cursor):
        self.cursor = cursor

    @property
    def rowcount(self):
        return self.cursor.rowcount

    def fetchone(self):
        row = self.cursor.fetchone()
        return Record(row) if row is not None else None

    def fetchall(self):
        return [Record(row) for row in self.cursor.fetchall()]


class PostgresConnection:
    """Adapt the control plane's small SQLite SQL dialect to PostgreSQL.

    This is deliberately limited to the control schema, not arbitrary SQL. JSON
    bodies stay TEXT so migrations and digest inputs do not reserialize records.
    """

    def __init__(self, dsn):
        try:
            import psycopg
            from psycopg.rows import dict_row
        except ImportError as exc:
            raise RuntimeError("Install .[postgres] to use a PostgreSQL control database") from exc
        self.connection = psycopg.connect(dsn, autocommit=True, row_factory=dict_row, connect_timeout=10)
        self.transactions = []
        self.columns = {}

    def __enter__(self):
        transaction = self.connection.transaction()
        transaction.__enter__()
        self.transactions.append(transaction)
        return self

    def __exit__(self, *exc):
        return self.transactions.pop().__exit__(*exc)

    def commit(self):
        # Transaction contexts commit on exit; standalone writes use autocommit.
        if not self.transactions:
            self.connection.commit()

    def close(self):
        self.connection.close()

    def executescript(self, script):
        with self:
            self.execute("BEGIN IMMEDIATE")
            self.connection.execute("""
                CREATE OR REPLACE FUNCTION evals_json_extract(document TEXT, path TEXT)
                RETURNS TEXT LANGUAGE SQL IMMUTABLE AS $$
                    SELECT jsonb_path_query_first(document::jsonb, path::jsonpath) #>> '{}'
                $$;
                CREATE OR REPLACE FUNCTION evals_json_each(document TEXT, path TEXT DEFAULT '$')
                RETURNS TABLE(value TEXT) LANGUAGE SQL IMMUTABLE AS $$
                    SELECT item::text FROM jsonb_array_elements(
                        jsonb_path_query_first(document::jsonb, path::jsonpath)
                    ) AS item
                $$;
                CREATE OR REPLACE FUNCTION evals_json_array_length(document TEXT, path TEXT)
                RETURNS INTEGER LANGUAGE SQL IMMUTABLE AS $$
                    SELECT jsonb_array_length(jsonb_path_query_first(document::jsonb, path::jsonpath))
                $$;
            """)
            script = re.sub(
                r"(CREATE TABLE IF NOT EXISTS \w+\s*\()(.*?)(\);)",
                lambda match: match[1] + match[2] + ", rowid BIGSERIAL UNIQUE" + match[3],
                script, flags=re.S,
            )
            self.connection.execute(self._sql(script))

    def _sql(self, sql):
        for name in ("json_extract", "json_each", "json_array_length"):
            sql = re.sub(r"\b" + name + r"\(", "evals_" + name + "(", sql)
        # The control plane has only these two JSON updates. Use typed jsonb
        # operators so strings, booleans and arrays retain their distinct types.
        sql = re.sub(
            r"json_set\(data_json,\s*'\$\._trace.spans',\s*json\('\[\]'\),\s*'\$\._trace.expired',\s*json\('true'\)\)",
            "jsonb_set(jsonb_set(data_json::jsonb, '{_trace,spans}', '[]'::jsonb), "
            "'{_trace,expired}', 'true'::jsonb)::text", sql,
        )
        sql = re.sub(
            r"json_set\(\s*data_json,\s*'\$\._trace.exported_at',\s*\?,\s*'\$\._trace.export_outcome',\s*\?\)",
            "jsonb_set(jsonb_set(data_json::jsonb, '{_trace,exported_at}', to_jsonb(?::text)), "
            "'{_trace,export_outcome}', to_jsonb(?::text))::text", sql,
        )
        sql = re.sub(
            r"(?<!:):([a-zA-Z_]\w*)",
            lambda match: f"%({match[1]})s" + (
                "::text" if match[1] in {"tenant", "project", "revision", "operation", "outcome"} else ""
            ), sql,
        )
        return sql.replace("?", "%s")

    def execute(self, sql, parameters=()):
        if sql.lstrip().upper().startswith("PRAGMA"):
            return None
        if sql.strip().upper() == "BEGIN IMMEDIATE":
            if not self.transactions:
                raise RuntimeError("A control-plane write requires a transaction context")
            return Cursor(self.connection.execute("SELECT pg_advisory_xact_lock(1163280723)"))
        insert = re.match(r"\s*INSERT(?: OR (IGNORE|REPLACE))? INTO (\w+)\s+VALUES", sql, re.I)
        if insert:
            mode, table = insert.groups()
            if table not in self.columns:
                rows = self.connection.execute(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema=current_schema() AND table_name=%s "
                    "AND column_name <> 'rowid' ORDER BY ordinal_position", (table,),
                ).fetchall()
                self.columns[table] = [row["column_name"] for row in rows]
            columns = self.columns[table]
            sql = re.sub(
                r"INSERT(?: OR (?:IGNORE|REPLACE))? INTO \w+\s+VALUES",
                f"INSERT INTO {table} ({', '.join(columns)}) VALUES", sql, count=1, flags=re.I,
            )
            if mode and mode.upper() == "IGNORE":
                sql += " ON CONFLICT DO NOTHING"
            elif mode:
                # The only replace operation in the control schema is the
                # campaign snapshot keyed by campaign_id.
                if table != "decided_campaigns":
                    raise ValueError("Unsupported replacement in PostgreSQL control schema")
                sql += " ON CONFLICT(campaign_id) DO UPDATE SET " + ", ".join(
                    f"{column}=excluded.{column}" for column in columns if column != "campaign_id"
                )
        return Cursor(self.connection.execute(self._sql(sql), parameters or None))
