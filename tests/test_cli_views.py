"""CLI read surfaces: list / show / resolve / dupes / quality / search (text + JSON paths).

All data is synthetic (``*.example`` domains, ``+1555-01xx`` phones, invented names). Rows are
seeded straight into a tmp-path store so each test controls exactly the shape it asserts on.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from universal_contacts import storage
from universal_contacts.cli import cli
from universal_contacts.engine import PeopleEngine
from universal_contacts.testing.factories import FROZEN_NOW

NOW_ISO = FROZEN_NOW.isoformat()
ID_A = "aaaaaaaa-1111-4111-8111-aaaaaaaaaaaa"
ID_B = "bbbbbbbb-2222-4222-8222-bbbbbbbbbbbb"
ID_C = "cccccccc-3333-4333-8333-cccccccccccc"
ID_D = "dddddddd-4444-4444-8444-dddddddddddd"
ID_E = "eeeeeeee-5555-4555-8555-eeeeeeeeeeee"


def _store(tmp_path: Path) -> tuple[str, Any]:
    db = str(tmp_path / "people.db")
    engine = PeopleEngine(db_path=db, now=FROZEN_NOW)
    engine.initialize()
    return db, engine._conn_or_raise()


def _p(conn: Any, cid: str, name: str) -> None:
    conn.execute(
        "INSERT INTO persons (id, preferred_name, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (cid, name, NOW_ISO, NOW_ISO),
    )


def _i(conn: Any, cid: str, id_type: str, value: str, source: str = "test") -> None:
    conn.execute(
        """INSERT INTO identifiers
           (canonical_id, identifier_type, value, normalized_value, source, observed_at)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (cid, id_type, value, value.lower(), source, NOW_ISO),
    )


def _run(args: list[str], obj: dict[str, Any] | None = None) -> Any:
    return CliRunner().invoke(cli, args, obj=obj)


class _Backplane:
    """Stand-in for a host composition root (the CLI's only window onto chat/calendar DBs)."""

    def __init__(
        self,
        texts: dict[str, list[str]] | None = None,
        appearances: list[dict[str, Any]] | None = None,
    ) -> None:
        self._texts = texts or {}
        self._appearances = appearances or []
        self.text_requests: list[list[str]] = []
        self.calendar_requests: list[list[str]] = []

    def inbound_message_texts(self, idents: list[str], limit: int) -> dict[str, list[str]]:
        assert limit == 50
        self.text_requests.append(list(idents))
        return {k: v for k, v in self._texts.items() if k in idents}

    def calendar_appearances(self, emails: list[str]) -> list[dict[str, Any]]:
        self.calendar_requests.append(list(emails))
        return self._appearances


# ── list ────────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_list_text_renders_identifiers_tags_and_imessage_snippets(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Zorvath Quell")
    _i(conn, ID_A, "email", "zorvath@corp.example", "apple_contacts")
    _i(conn, ID_A, "phone_e164", "+15555550101", "imessage")
    _i(conn, ID_A, "imessage_handle", "zq-handle@chat.example", "imessage")
    _i(conn, ID_A, "custom_kind", "custom-value", "imessage")  # not in priority order
    _p(conn, ID_B, "Shortcode Sender")
    _i(conn, ID_B, "phone_e164", "72345", "imessage")
    _i(conn, ID_B, "imessage_handle", "+18005550100", "imessage")
    _p(conn, ID_C, "No Identifiers")  # no sources → "?"
    conn.commit()

    bp = _Backplane(
        texts={
            "+15555550101": ["See you at noon\nok", "Hi, I'm Zorvath Quell, nice to meet you"],
            "zq-handle@chat.example": ["no names in here at all"],
            "72345": [],  # empty → skipped
        }
    )
    result = _run(["--db", db, "list"], obj={"backplane": bp})
    assert result.exit_code == 0, result.output
    out = result.output
    assert f"── Zorvath Quell  [{ID_A}]  (apple_contacts · imessage)" in out
    assert f"── No Identifiers  [{ID_C}]  (?)" in out
    # priority order: email before phone, unknown types last
    assert out.index("zorvath@corp.example") < out.index("+15555550101") < out.index("custom-value")
    assert "[short code (automated)]" in out
    assert "[toll-free (business)]" in out
    assert "maybe name            Zorvath\n" in out
    assert 'last msg              "See you at noon ok"' in out
    assert 'last msg              "no names in here at all"' in out
    assert out.rstrip().endswith("3 persons")
    # the snippets request covered both imessage phones and handles
    assert set(bp.text_requests[0]) >= {"+15555550101", "zq-handle@chat.example", "72345"}


@pytest.mark.unit
def test_list_text_without_backplane_has_no_snippets(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Ilvra Tamsin")
    _i(conn, ID_A, "phone_e164", "+15555550102", "imessage")
    conn.commit()
    result = _run(["--db", db, "list"])
    assert result.exit_code == 0, result.output
    assert "last msg" not in result.output
    assert "1 persons" in result.output


@pytest.mark.unit
def test_list_hide_automated_keeps_people_drops_shortcodes(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Real Person")
    _i(conn, ID_A, "email", "real@corp.example")
    _i(conn, ID_A, "phone_e164", "12345")  # has email → never automated
    _p(conn, ID_B, "Bank Alerts")
    _i(conn, ID_B, "phone_e164", "12345678")  # digits > 6 → not a short code
    _i(conn, ID_B, "whatsapp_phone", "+18885550100")
    _p(conn, ID_C, "Pure Shortcode")
    _i(conn, ID_C, "phone_e164", "55501")
    _i(conn, ID_C, "imessage_id", "+18775550100")
    _p(conn, ID_D, "Twitter Only")
    _i(conn, ID_D, "twitter_handle", "@twonly")  # no phones/handles → not automated
    conn.commit()

    result = _run(["--db", db, "list", "--hide-automated", "--json"])
    assert result.exit_code == 0, result.output
    names = {r["preferred_name"] for r in json.loads(result.output)}
    assert names == {"Real Person", "Bank Alerts", "Twitter Only"}


@pytest.mark.unit
def test_list_legacy_calendar_and_mail_only_exclude_contact_records(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Calendar Only")
    _i(conn, ID_A, "calendar_email", "cal@corp.example", "google_calendar")
    _p(conn, ID_B, "Calendar And Contact")
    _i(conn, ID_B, "calendar_email", "both@corp.example", "apple_calendar")
    _i(conn, ID_B, "email", "both2@corp.example", "apple_contacts")
    _p(conn, ID_C, "Mail Only")
    _i(conn, ID_C, "email", "mail@corp.example", "gmail")
    conn.commit()

    cal = _run(["--db", db, "list", "--calendar-only", "--json"])
    assert cal.exit_code == 0, cal.output
    assert [r["preferred_name"] for r in json.loads(cal.output)] == ["Calendar Only"]

    mail = _run(["--db", db, "list", "--mail-only", "--json"])
    assert mail.exit_code == 0, mail.output
    assert [r["preferred_name"] for r in json.loads(mail.output)] == ["Mail Only"]

    # The explicit --source form does NOT exclude contact-backed records.
    src = _run(["--db", db, "list", "--source", "calendar", "--json"])
    assert {r["preferred_name"] for r in json.loads(src.output)} == {
        "Calendar Only",
        "Calendar And Contact",
    }


# ── show ────────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_show_unknown_person_exits_1_text_and_json(tmp_path: Path) -> None:
    db, _ = _store(tmp_path)
    text = _run(["show", "nobody@nowhere.example", "--db", db])
    assert text.exit_code == 1
    assert "No active person matches this reference." in text.output
    assert "Next step: Search for the person" in text.output
    js = _run(["show", "nobody@nowhere.example", "--db", db, "--json"])
    assert js.exit_code == 1
    error = json.loads(js.output)
    assert (error["error"], error["code"]) == ("PersonNotFoundError", "PERSON_NOT_FOUND_ERROR")
    assert error["details"]["user_action"]


def _seed_show_person(tmp_path: Path) -> tuple[str, Any]:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Vessa Orlin")
    _i(conn, ID_A, "email", "vessa@corp.example", "apple_contacts")
    _i(conn, ID_A, "calendar_email", "VOrlin@cal.example", "apple_calendar")
    _p(conn, ID_B, "Brannoch Ide")
    _i(conn, ID_B, "email", "brannoch@corp.example")
    storage.upsert_name_variant(conn, ID_A, "V. Orlin", "apple_calendar")
    storage.set_owner(conn, ID_A, source="user_confirmed", confirmed_at=NOW_ISO)
    conn.commit()
    return db, conn


_APPEARANCE_FULL = {
    "start": "2026-05-04T10:00:00+00:00",
    "title": "Quarterly sync",
    "this_attendee": {"display_name": "Vessa Orlin", "status": "accepted", "is_organizer": False},
    "organizer": {"display_name": "Brannoch Ide", "email": "brannoch@corp.example"},
    "location": "Room 4",
    "meeting_url": "https://meet.example/abc",
    "notes": "Agenda:\nitem one",
    "all_attendees": [
        {"display_name": "Brannoch Ide", "email": "brannoch@corp.example", "is_organizer": True},
        {"display_name": "Vessa Orlin", "email": "vessa@corp.example", "is_organizer": False},
    ],
}
_APPEARANCE_BARE = {
    "start": "2026-05-05T09:00:00+00:00",
    "title": None,
    "this_attendee": {"display_name": None, "status": "tentative", "is_organizer": True},
    "organizer": None,
    "location": None,
    "meeting_url": None,
    "notes": None,
    "all_attendees": [],
}


@pytest.mark.unit
def test_show_text_owner_variants_facts_and_calendar(tmp_path: Path) -> None:
    db, _ = _seed_show_person(tmp_path)
    engine = PeopleEngine(db_path=db, now=FROZEN_NOW)
    engine.initialize()
    engine.assert_fact("alias", ID_A, value="Vee")
    engine.assert_fact("not_same", ID_A, other_person_id=ID_B)
    engine.assert_fact("not_same", ID_B, other_person_id=ID_A)

    bp = _Backplane(appearances=[_APPEARANCE_FULL, _APPEARANCE_BARE])
    result = _run(["show", ID_A[:8], "--db", db, "--include-event-data"], obj={"backplane": bp})
    assert result.exit_code == 0, result.output
    out = result.output
    assert f"Vessa Orlin  [{ID_A}]  [owner ★]" in out
    assert "email                      vessa@corp.example  (via apple_contacts)" in out
    assert "V. Orlin  (apple_calendar, seen 1x)" in out
    assert "Owner facts:" in out
    assert "    alias Vee" in out
    # both directions of the distinct-person fact render the OTHER party as the peer
    assert out.count(f"    not_same  [{ID_B}]") == 2
    assert "Calendar appearances (2 events):" in out
    assert "── 2026-05-04  Quarterly sync" in out
    assert "organizer    : 'Brannoch Ide'  <brannoch@corp.example>" in out
    assert "location     : Room 4" in out
    assert "meeting_url  : https://meet.example/abc" in out
    assert "notes        : Agenda: item one" in out
    assert "'Brannoch Ide' [org]  <brannoch@corp.example>" in out
    assert "── 2026-05-05  (no title)" in out
    # emails from both email + calendar_email types are lower-cased for the host lookup
    assert sorted(bp.calendar_requests[0]) == ["vessa@corp.example", "vorlin@cal.example"]


@pytest.mark.unit
def test_show_json_include_events_without_backplane_or_email(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_C, "Phone Person")
    _i(conn, ID_C, "phone_e164", "+15555550103")
    conn.commit()
    result = _run(["show", ID_C, "--db", db, "--include-event-data", "--json"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["calendar_appearances"] == []
    assert data["is_owner"] is False
    assert data["owner_facts"] == []

    # Emails known but no backplane → still an honest empty list.
    (tmp_path / "second").mkdir()
    db2, _ = _seed_show_person(tmp_path / "second")
    data2 = json.loads(_run(["show", ID_A, "--db", db2, "--include-event-data", "--json"]).output)
    assert data2["calendar_appearances"] == []
    assert data2["is_owner"] is True


@pytest.mark.unit
def test_show_text_plain_person_has_no_optional_sections(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_C, "Plain Person")
    _i(conn, ID_C, "email", "plain@corp.example")
    conn.commit()
    result = _run(["show", ID_C, "--db", db])
    assert result.exit_code == 0, result.output
    assert "[owner" not in result.output
    assert "Name variants" not in result.output
    assert "Owner facts" not in result.output
    assert "Calendar appearances" not in result.output


# ── resolve ─────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_resolve_found_and_missing_text_and_json(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Resolva Kint")
    _i(conn, ID_A, "email", "resolva@corp.example")
    _i(conn, ID_A, "phone_e164", "+15555550104")
    conn.commit()

    text = _run(["resolve", "resolva@corp.example", "--db", db])
    assert text.exit_code == 0, text.output
    assert f"Resolva Kint  [{ID_A}]" in text.output
    assert "2 identifiers" in text.output

    js = json.loads(_run(["resolve", "resolva@corp.example", "--db", db, "--json"]).output)
    assert js == {
        "identifier": "resolva@corp.example",
        "type": "email",
        "canonical_id": ID_A,
        "preferred_name": "Resolva Kint",
        "identifier_count": 2,
    }

    miss = _run(["resolve", "ghost@corp.example", "--db", db])
    assert miss.exit_code == 0
    assert "No person found for email:ghost@corp.example" in miss.output
    miss_js = json.loads(_run(["resolve", "ghost@corp.example", "--db", db, "--json"]).output)
    assert miss_js == {"identifier": "ghost@corp.example", "person": None}


@pytest.mark.unit
def test_resolve_reports_db_inconsistency(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An identifier that resolves to a canonical whose person row is gone is surfaced loudly."""
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Dangling Ref")
    _i(conn, ID_A, "email", "dangling@corp.example")
    conn.commit()
    monkeypatch.setattr(PeopleEngine, "get_person", lambda self, cid: None)

    text = _run(["resolve", "dangling@corp.example", "--db", db])
    assert text.exit_code == 0
    assert "Canonical ID found but person record missing (DB inconsistency)" in text.output
    js = json.loads(_run(["resolve", "dangling@corp.example", "--db", db, "--json"]).output)
    assert js == {"identifier": "dangling@corp.example", "person": None}


# ── dupes ───────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_dupes_text_empty(tmp_path: Path) -> None:
    db, _ = _store(tmp_path)
    result = _run(["dupes", "--db", db])
    assert result.exit_code == 0
    assert "No duplicates found." in result.output


@pytest.mark.unit
def test_dupes_text_groups_sorted_and_rendered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Thessaly Brandt")
    _i(conn, ID_A, "email", "thessaly@corp.example", "gmail")
    _p(conn, ID_B, "Thessaly Brandt")
    _i(conn, ID_B, "phone_e164", "+15555550105", "apple_contacts")
    _p(conn, ID_C, "Thessaly Brandt")  # no email/phone
    conn.commit()

    real = PeopleEngine.find_duplicate_groups

    def with_unknown_and_low(self: PeopleEngine, *, fuzzy: bool = False) -> list[dict[str, Any]]:
        groups = real(self, fuzzy=fuzzy)
        member = {"canonical_id": ID_D, "preferred_name": "Odd", "emails": [], "phones": []}
        return [
            {"facet": "weird", "confidence": "UNRATED", "match_value": "x", "members": [member]},
            {"facet": "fuzzy_name", "confidence": "LOW", "match_value": "y", "members": [member]},
            *groups,
        ]

    monkeypatch.setattr(PeopleEngine, "find_duplicate_groups", with_unknown_and_low)
    result = _run(["dupes", "--db", db])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "3 potential duplicate group(s):" in out
    assert "🟡 MEDIUM  match=" in out
    # confidence ordering: MEDIUM before LOW before unknown
    assert out.index("MEDIUM") < out.index("🔵 LOW") < out.index("UNRATED")
    assert "email:thessaly@corp.example" in out
    assert "phone:+15555550105" in out
    assert "(no email/phone)" in out
    assert "→ universal-contacts show" in out


# ── quality ─────────────────────────────────────────────────────────────────


@pytest.mark.unit
def test_quality_text_empty_and_listed(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    empty = _run(["quality", "--db", db])
    assert empty.exit_code == 0
    assert "No quality issues found." in empty.output

    _p(conn, ID_A, "zz")  # junk (≤2 chars)
    _i(conn, ID_A, "email", "zz@corp.example")
    _p(conn, ID_B, "Phonia Rell")
    _i(conn, ID_B, "phone_e164", "+15555550106")
    conn.commit()
    result = _run(["quality", "--db", db])
    assert result.exit_code == 0, result.output
    assert "issue(s) found" in result.output
    assert "junk_name" in result.output
    assert f"[{ID_A}]  'zz'  —  junk_name:" in result.output


# ── search ──────────────────────────────────────────────────────────────────


def _default_store() -> tuple[str, Any]:
    """The store the bare CLI opens (under the per-test isolated home)."""
    from universal_contacts.schemas.data_dir import DataDir

    data_dir = DataDir.default()
    data_dir.ensure()
    db = data_dir.for_engine("people")
    engine = PeopleEngine(db_path=db, now=FROZEN_NOW)
    engine.initialize()
    return db, engine._conn_or_raise()


@pytest.mark.unit
def test_search_text_lists_matches() -> None:
    _, conn = _default_store()
    _p(conn, ID_A, "Quorra Vandt")
    _i(conn, ID_A, "email", "quorra@corp.example")
    _p(conn, ID_B, "Other Body")
    conn.commit()
    engine = PeopleEngine(db_path=_default_store()[0], now=FROZEN_NOW)
    engine.initialize()
    engine.reindex()

    result = _run(["search", "quorra"])
    assert result.exit_code == 0, result.output
    assert result.output.strip().splitlines() == [f"Quorra Vandt [{ID_A}]"]


@pytest.mark.unit
def test_list_text_without_imessage_records_skips_snippet_lookup(tmp_path: Path) -> None:
    db, conn = _store(tmp_path)
    _p(conn, ID_A, "Mail Only Person")
    _i(conn, ID_A, "email", "mailonly@corp.example", "gmail")
    conn.commit()
    bp = _Backplane()
    result = _run(["--db", db, "list"], obj={"backplane": bp})
    assert result.exit_code == 0, result.output
    assert "mailonly@corp.example" in result.output
    assert bp.text_requests == []
