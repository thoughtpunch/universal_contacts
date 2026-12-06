"""Import a decrypted Roselyn ``people.db`` into a universal_contacts store (plaintext SQLite).

The universal_contacts schema is a 1:1 extraction of Roselyn's roz-people schema, so this is a
lossless table-by-table copy with explicit column lists (original ids/seqs preserved). The one
derived structure, the ``persons_fts`` search index, is NOT copied — it is rebuilt from durable
state for live persons only (Roselyn's copy carried orphan rows for deleted persons).

Usage:
    python scripts/import_roselyn.py SOURCE_PEOPLE_DB [--dest PATH] [--json]

Refuses to overwrite an existing destination. Prints aggregates only — never names/identifiers.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from pathlib import Path

import click

from universal_contacts import storage
from universal_contacts.schemas.data_dir import DataDir
from universal_contacts.storage import PeopleDB

# persons first so FK-bearing tables land after their parent; the rest follow schema order.
_FTS_DDL = """
    CREATE VIRTUAL TABLE IF NOT EXISTS persons_fts
    USING fts5(canonical_id UNINDEXED, preferred_name, identifier_values)
"""


def _tables(conn: sqlite3.Connection, schema: str) -> list[str]:
    rows = conn.execute(
        f"SELECT name FROM {schema}.sqlite_master WHERE type='table' "
        "AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'persons_fts%' ORDER BY name"
    ).fetchall()
    return [r[0] for r in rows]


def _columns(conn: sqlite3.Connection, schema: str, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f'PRAGMA {schema}.table_info("{table}")')]


def import_people(source: Path, dest: Path) -> dict[str, object]:
    if not source.is_file():
        raise click.ClickException(f"source not found: {source}")
    with open(source, "rb") as fh:
        if fh.read(15) != b"SQLite format 3":
            raise click.ClickException(
                f"{source} is not plaintext SQLite (still encrypted?). Decrypt it first."
            )
    if dest.exists():
        raise click.ClickException(
            f"destination already exists: {dest} — move it aside first; this importer never "
            "overwrites a store."
        )
    os.umask(0o077)
    dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    db = PeopleDB(str(dest))
    with db.connection() as conn:
        storage.create_tables(conn)

    # uri=True so the source can be ATTACHed read-only via a file: URI.
    conn = sqlite3.connect(dest.resolve().as_uri(), uri=True)
    report: dict[str, object] = {"source": str(source), "dest": str(dest), "tables": {}}
    try:
        conn.execute("PRAGMA foreign_keys = OFF")  # bulk load; checked explicitly below
        conn.execute("ATTACH DATABASE ? AS src", (f"file:{source}?mode=ro",))
        src_tables, dst_tables = set(_tables(conn, "src")), set(_tables(conn, "main"))
        missing = sorted(src_tables - dst_tables)
        if missing:
            raise click.ClickException(f"source tables with no destination: {missing}")
        order = ["persons"] + sorted(src_tables - {"persons"})
        tables: dict[str, dict[str, int]] = {}
        conn.execute("BEGIN")
        for t in order:
            src_cols = _columns(conn, "src", t)
            dst_cols = set(_columns(conn, "main", t))
            extra = [c for c in src_cols if c not in dst_cols]
            if extra:
                raise click.ClickException(f"{t}: source columns missing in destination: {extra}")
            cols = ", ".join(f'"{c}"' for c in src_cols)
            # sync_state etc. may be pre-seeded by create_tables; source is authoritative.
            conn.execute(f'DELETE FROM main."{t}"')
            conn.execute(f'INSERT INTO main."{t}" ({cols}) SELECT {cols} FROM src."{t}"')
            n_src = conn.execute(f'SELECT count(*) FROM src."{t}"').fetchone()[0]
            n_dst = conn.execute(f'SELECT count(*) FROM main."{t}"').fetchone()[0]
            tables[t] = {"source": n_src, "dest": n_dst}
        if "sqlite_sequence" in {r[0] for r in conn.execute("SELECT name FROM src.sqlite_master")}:
            conn.execute("DELETE FROM main.sqlite_sequence")
            conn.execute("INSERT INTO main.sqlite_sequence SELECT * FROM src.sqlite_sequence")
        conn.execute("COMMIT")
        conn.execute("DETACH DATABASE src")

        fk_violations = conn.execute("PRAGMA foreign_key_check").fetchall()

        # Rebuild the search index from durable state, live persons only.
        conn.execute(_FTS_DDL)
        conn.execute("DELETE FROM persons_fts")
        live = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM persons WHERE is_active = 1 "
                "AND merged_into_canonical_id IS NULL AND forgotten_at IS NULL"
            )
        ]
        for pid in live:
            storage.refresh_fts_for_person(conn, pid, fts_available=True)
        conn.commit()

        report["tables"] = tables
        report["parity_ok"] = all(v["source"] == v["dest"] for v in tables.values())
        report["fk_violations"] = len(fk_violations)
        report["fts_rows"] = conn.execute("SELECT count(*) FROM persons_fts").fetchone()[0]
        report["live_persons"] = len(live)
        report["owner_rows"] = conn.execute(
            "SELECT count(*) FROM persons WHERE is_owner = 1"
        ).fetchone()[0]
        report["integrity"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
    except BaseException:
        conn.close()
        for suffix in ("", "-wal", "-shm"):
            Path(f"{dest}{suffix}").unlink(missing_ok=True)
        raise
    conn.close()
    for suffix in ("", "-wal", "-shm"):
        p = Path(f"{dest}{suffix}")
        if p.exists():
            os.chmod(p, 0o600)
    return report


@click.command()
@click.argument("source", type=click.Path(path_type=Path))
@click.option(
    "--dest",
    type=click.Path(path_type=Path),
    default=None,
    help="Destination store (default: the universal_contacts people.db).",
)
@click.option("--json", "as_json", is_flag=True)
def main(source: Path, dest: Path | None, as_json: bool) -> None:
    target = dest or Path(DataDir.default().for_engine("people"))
    report = import_people(source, target)
    if as_json:
        click.echo(json.dumps(report, indent=2))
        return
    tables = report["tables"]
    assert isinstance(tables, dict)
    for t, v in tables.items():
        flag = "OK " if v["source"] == v["dest"] else "BAD"
        click.echo(f"{flag} {t:32s} {v['dest']:>8d}")
    for k in ("parity_ok", "fk_violations", "integrity", "owner_rows", "live_persons", "fts_rows"):
        click.echo(f"{k}: {report[k]}")
    click.echo(f"-> {report['dest']}")
    ok = (
        report["parity_ok"]
        and report["fk_violations"] == 0
        and report["integrity"] == "ok"
        and report["owner_rows"] == 1
    )
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
