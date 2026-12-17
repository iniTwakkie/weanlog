"""Mirror the tracker into SQLite (built in) or PostgreSQL (``pip install weanlog[postgres]``).

Each fetched day is mirrored exactly: rows the app no longer shows for that day are deleted,
so repeat runs pick up edits and deletions. Only the local database is ever written; the
Solid Starts account is only read.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable
from typing import Any

from .fetch import Baby, DayResult

TABLES = ("babies", "food_logs", "day_entries")

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS babies (
    baby_id TEXT PRIMARY KEY, name TEXT, dob TEXT, raw TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS food_logs (
    id TEXT PRIMARY KEY, log_id TEXT, baby_id TEXT NOT NULL, date TEXT NOT NULL, logged_at TEXT,
    food_id TEXT, food TEXT, slug TEXT, allergens TEXT NOT NULL, reactions TEXT NOT NULL,
    notes TEXT, try_again INTEGER, is_allergy_report INTEGER, is_favorite INTEGER,
    raw TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS food_logs_baby_date ON food_logs (baby_id, date);
CREATE TABLE IF NOT EXISTS day_entries (
    kind TEXT NOT NULL, id TEXT NOT NULL, baby_id TEXT NOT NULL, date TEXT NOT NULL,
    logged_at TEXT, title TEXT, raw TEXT NOT NULL, PRIMARY KEY (kind, id)
);
CREATE INDEX IF NOT EXISTS day_entries_baby_date ON day_entries (baby_id, date);
"""

POSTGRES_SCHEMA = """
CREATE SCHEMA IF NOT EXISTS {schema};
CREATE TABLE IF NOT EXISTS {schema}.babies (
    baby_id text PRIMARY KEY, name text, dob date, raw jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS {schema}.food_logs (
    id text PRIMARY KEY, log_id text, baby_id text NOT NULL, date date NOT NULL,
    logged_at timestamptz, food_id text, food text, slug text,
    allergens text[] NOT NULL DEFAULT '{{}}', reactions jsonb NOT NULL DEFAULT '[]',
    notes text, try_again boolean, is_allergy_report boolean, is_favorite boolean,
    raw jsonb NOT NULL, first_seen_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS food_logs_baby_date ON {schema}.food_logs (baby_id, date DESC);
CREATE TABLE IF NOT EXISTS {schema}.day_entries (
    kind text NOT NULL, id text NOT NULL, baby_id text NOT NULL, date date NOT NULL,
    logged_at timestamptz, title text, raw jsonb NOT NULL,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (kind, id)
);
CREATE INDEX IF NOT EXISTS day_entries_baby_date ON {schema}.day_entries (baby_id, date DESC);
"""


class Store:
    """Base class: ``begin`` -> ``upsert_baby``/``mirror_day`` -> ``commit``."""

    def __init__(self) -> None:
        self.counts = {"inserted": 0, "updated": 0, "deleted": 0, "days": 0}

    def known_days(self, baby_id: str) -> list[str]:
        raise NotImplementedError

    def upsert_baby(self, baby: Baby, raw: dict[str, Any]) -> None:
        raise NotImplementedError

    def mirror_day(self, day: DayResult) -> None:
        raise NotImplementedError

    def commit(self) -> None:
        raise NotImplementedError

    def close(self) -> None:
        raise NotImplementedError

    def mirror(self, days: Iterable[DayResult]) -> dict[str, int]:
        for day in days:
            self.mirror_day(day)
        self.commit()
        return self.counts


class SQLiteStore(Store):
    def __init__(self, path: str) -> None:
        super().__init__()
        self.conn = sqlite3.connect(path)
        self.conn.executescript(SQLITE_SCHEMA)

    def known_days(self, baby_id: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT date FROM food_logs WHERE baby_id = ? UNION SELECT date FROM day_entries "
            "WHERE baby_id = ?", (baby_id, baby_id)).fetchall()
        return [r[0] for r in rows]

    def upsert_baby(self, baby: Baby, raw: dict[str, Any]) -> None:
        self.conn.execute(
            "INSERT INTO babies (baby_id, name, dob, raw) VALUES (?,?,?,?) ON CONFLICT (baby_id) "
            "DO UPDATE SET name = excluded.name, dob = excluded.dob, raw = excluded.raw",
            (baby.baby_id, baby.name, baby.dob, json.dumps(raw, sort_keys=True)))

    def _upsert(self, table: str, key_cols: tuple[str, ...], row: dict[str, Any]) -> None:
        where = " AND ".join(f"{k} = ?" for k in key_cols)
        old = self.conn.execute(f"SELECT raw FROM {table} WHERE {where}",
                                tuple(row[k] for k in key_cols)).fetchone()
        if old and old[0] == row["raw"]:
            return
        cols = ", ".join(row)
        marks = ", ".join("?" for _ in row)
        updates = ", ".join(f"{c} = excluded.{c}" for c in row if c not in key_cols)
        self.conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks}) ON CONFLICT "
                          f"({', '.join(key_cols)}) DO UPDATE SET {updates}", tuple(row.values()))
        self.counts["updated" if old else "inserted"] += 1

    def mirror_day(self, day: DayResult) -> None:
        self.counts["days"] += 1
        keep = []
        for f in day.foods:
            keep.append(f.id)
            self._upsert("food_logs", ("id",), {
                "id": f.id, "log_id": f.log_id, "baby_id": f.baby_id, "date": f.date,
                "logged_at": f.logged_at, "food_id": f.food_id, "food": f.food, "slug": f.slug,
                "allergens": json.dumps(f.allergens), "reactions": json.dumps(f.reactions),
                "notes": f.notes, "try_again": f.try_again, "is_allergy_report": f.is_allergy_report,
                "is_favorite": f.is_favorite, "raw": json.dumps(f.raw, sort_keys=True)})
        marks = ",".join("?" for _ in keep) or "NULL"
        cur = self.conn.execute(f"DELETE FROM food_logs WHERE baby_id = ? AND date = ? "
                                f"AND id NOT IN ({marks})", (day.baby_id, day.date, *keep))
        self.counts["deleted"] += cur.rowcount
        for kind in ("meal", "note"):
            keep = []
            for e in (x for x in day.entries if x.kind == kind):
                keep.append(e.id)
                self._upsert("day_entries", ("kind", "id"), {
                    "kind": kind, "id": e.id, "baby_id": e.baby_id, "date": e.date,
                    "logged_at": e.logged_at, "title": e.title,
                    "raw": json.dumps(e.raw, sort_keys=True)})
            marks = ",".join("?" for _ in keep) or "NULL"
            cur = self.conn.execute(f"DELETE FROM day_entries WHERE kind = ? AND baby_id = ? "
                                    f"AND date = ? AND id NOT IN ({marks})",
                                    (kind, day.baby_id, day.date, *keep))
            self.counts["deleted"] += cur.rowcount

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


class PostgresStore(Store):
    def __init__(self, url: str, schema: str = "solids") -> None:
        super().__init__()
        try:
            import psycopg
            from psycopg.types.json import Jsonb
        except ImportError as exc:  # pragma: no cover - depends on the optional extra
            raise RuntimeError("PostgreSQL needs: pip install 'weanlog[postgres]'") from exc
        if not schema.replace("_", "").isalnum():
            raise ValueError("schema must be alphanumeric")
        self.schema = schema
        self.Jsonb = Jsonb
        self.conn = psycopg.connect(url)
        with self.conn.cursor() as cur:
            cur.execute(POSTGRES_SCHEMA.format(schema=schema))

    def known_days(self, baby_id: str) -> list[str]:
        with self.conn.cursor() as cur:
            cur.execute(f"SELECT date FROM {self.schema}.food_logs WHERE baby_id = %s UNION "
                        f"SELECT date FROM {self.schema}.day_entries WHERE baby_id = %s",
                        (baby_id, baby_id))
            return [r[0].isoformat() for r in cur.fetchall()]

    def upsert_baby(self, baby: Baby, raw: dict[str, Any]) -> None:
        with self.conn.cursor() as cur:
            cur.execute(f"INSERT INTO {self.schema}.babies (baby_id, name, dob, raw) "
                        "VALUES (%s,%s,%s,%s) ON CONFLICT (baby_id) DO UPDATE SET "
                        "name = EXCLUDED.name, dob = EXCLUDED.dob, raw = EXCLUDED.raw, "
                        "updated_at = now()", (baby.baby_id, baby.name, baby.dob, self.Jsonb(raw)))

    def _count(self, cur: Any) -> None:
        row = cur.fetchone()
        if row:
            self.counts["inserted" if row[0] else "updated"] += 1

    def mirror_day(self, day: DayResult) -> None:
        s, J = self.schema, self.Jsonb
        self.counts["days"] += 1
        with self.conn.cursor() as cur:
            for f in day.foods:
                cur.execute(
                    f"""INSERT INTO {s}.food_logs AS t (id, log_id, baby_id, date, logged_at, food_id,
                        food, slug, allergens, reactions, notes, try_again, is_allergy_report,
                        is_favorite, raw) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (id) DO UPDATE SET log_id = EXCLUDED.log_id, date = EXCLUDED.date,
                        logged_at = EXCLUDED.logged_at, food_id = EXCLUDED.food_id,
                        food = EXCLUDED.food, slug = EXCLUDED.slug, allergens = EXCLUDED.allergens,
                        reactions = EXCLUDED.reactions, notes = EXCLUDED.notes,
                        try_again = EXCLUDED.try_again, is_allergy_report = EXCLUDED.is_allergy_report,
                        is_favorite = EXCLUDED.is_favorite, raw = EXCLUDED.raw, updated_at = now()
                    WHERE t.raw IS DISTINCT FROM EXCLUDED.raw RETURNING (xmax = 0)""",
                    (f.id, f.log_id, f.baby_id, f.date, f.logged_at, f.food_id, f.food, f.slug,
                     f.allergens, J(f.reactions), f.notes, f.try_again, f.is_allergy_report,
                     f.is_favorite, J(f.raw)))
                self._count(cur)
            cur.execute(f"DELETE FROM {s}.food_logs WHERE baby_id = %s AND date = %s "
                        "AND NOT (id = ANY(%s))", (day.baby_id, day.date, [f.id for f in day.foods]))
            self.counts["deleted"] += cur.rowcount
            for kind in ("meal", "note"):
                items = [e for e in day.entries if e.kind == kind]
                for e in items:
                    cur.execute(
                        f"""INSERT INTO {s}.day_entries AS t (kind, id, baby_id, date, logged_at,
                            title, raw) VALUES (%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT (kind, id) DO UPDATE SET date = EXCLUDED.date,
                            logged_at = EXCLUDED.logged_at, title = EXCLUDED.title,
                            raw = EXCLUDED.raw, updated_at = now()
                        WHERE t.raw IS DISTINCT FROM EXCLUDED.raw RETURNING (xmax = 0)""",
                        (kind, e.id, e.baby_id, e.date, e.logged_at, e.title, J(e.raw)))
                    self._count(cur)
                cur.execute(f"DELETE FROM {s}.day_entries WHERE kind = %s AND baby_id = %s "
                            "AND date = %s AND NOT (id = ANY(%s))",
                            (kind, day.baby_id, day.date, [e.id for e in items]))
                self.counts["deleted"] += cur.rowcount

    def commit(self) -> None:
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()


def open_store(target: str, schema: str = "solids") -> Store:
    if target.startswith(("postgres://", "postgresql://")):
        return PostgresStore(target, schema)
    path = target[len("sqlite:///"):] if target.startswith("sqlite:///") else target
    return SQLiteStore(path)
