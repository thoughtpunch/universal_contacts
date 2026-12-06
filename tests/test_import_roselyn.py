"""scripts/import_roselyn.py — lossless people.db import + live-only search index (synthetic data)."""

from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path

import click
import pytest

from universal_contacts import storage

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "import_roselyn.py"
_spec = importlib.util.spec_from_file_location("import_roselyn", _SCRIPT)
assert _spec and _spec.loader
import_roselyn = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(import_roselyn)

NOW = "2024-01-15T12:00:00+00:00"


def _source(tmp_path: Path) -> Path:
    src = tmp_path / "source_people.db"
    conn = sqlite3.connect(src)
    storage.create_tables(conn)
    persons = [
        ("owner-1", "Owner Example", 1, 1, None),
        ("alice-1", "Alice Example", 0, 1, None),
        ("alice-old", "Alice Example", 0, 0, "alice-1"),  # merged away
    ]
    for cid, name, is_owner, active, merged_into in persons:
        conn.execute(
            "INSERT INTO persons (id, preferred_name, is_owner, created_at, updated_at,"
            " is_active, merged_into_canonical_id, merged_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (cid, name, is_owner, NOW, NOW, active, merged_into, NOW if merged_into else None),
        )
    conn.execute(
        "INSERT INTO identifiers (canonical_id, identifier_type, value, normalized_value,"
        " source, observed_at) VALUES ('alice-1', 'email', 'alice@example.com',"
        " 'alice@example.com', 'test', ?)",
        (NOW,),
    )
    conn.commit()
    conn.close()
    return src


@pytest.mark.fixture
def test_import_is_lossless_and_indexes_live_persons_only(tmp_path: Path) -> None:
    dest = tmp_path / "out" / "people.db"
    report = import_roselyn.import_people(_source(tmp_path), dest)
    assert report["parity_ok"] is True
    assert report["fk_violations"] == 0
    assert report["integrity"] == "ok"
    assert report["owner_rows"] == 1
    tables = report["tables"]
    assert isinstance(tables, dict)
    assert tables["persons"] == {"source": 3, "dest": 3}
    conn = sqlite3.connect(dest)
    indexed = {r[0] for r in conn.execute("SELECT canonical_id FROM persons_fts")}
    assert indexed == {"owner-1", "alice-1"}  # merged-away row never answers a search
    hit = conn.execute(
        "SELECT canonical_id FROM persons_fts WHERE persons_fts MATCH '\"alice@example.com\"'"
    ).fetchall()
    assert hit == [("alice-1",)]


@pytest.mark.fixture
def test_import_is_deterministic(tmp_path: Path) -> None:
    src = _source(tmp_path)
    a = import_roselyn.import_people(src, tmp_path / "a.db")
    b = import_roselyn.import_people(src, tmp_path / "b.db")
    for r in (a, b):
        r.pop("dest")
    assert a == b


@pytest.mark.unit
def test_import_refuses_to_overwrite(tmp_path: Path) -> None:
    dest = tmp_path / "people.db"
    dest.write_bytes(b"existing")
    with pytest.raises(click.ClickException, match="already exists"):
        import_roselyn.import_people(_source(tmp_path), dest)
    assert dest.read_bytes() == b"existing"


@pytest.mark.unit
def test_import_refuses_encrypted_source(tmp_path: Path) -> None:
    src = tmp_path / "encrypted.db"
    src.write_bytes(b"\x8f" * 64)  # SQLCipher files have no plaintext SQLite header
    with pytest.raises(click.ClickException, match="not plaintext SQLite"):
        import_roselyn.import_people(src, tmp_path / "out.db")
    assert not (tmp_path / "out.db").exists()
