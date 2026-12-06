"""universal-contacts CLI — standalone entry point (also mountable as a subgroup by a host app)."""

from __future__ import annotations

import json
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import click

from universal_contacts.engine import PeopleEngine
from universal_contacts.file_contacts import ContactFormat, export_contacts, import_contacts
from universal_contacts.name_extraction import NameExtractionInput, NameExtractor
from universal_contacts.schemas.config import env_flag
from universal_contacts.schemas.data_dir import DataDir
from universal_contacts.schemas.errors import (
    ProviderAuthError,
    ProviderUnavailableError,
    UniversalContactsError,
)
from universal_contacts.schemas.ids import CanonicalID


def _jdump(data: object, _pretty: bool = False) -> str:
    """Serialize to JSON."""
    return json.dumps(data, ensure_ascii=False, default=str)


_TOLL_FREE_PREFIXES = {"+1800", "+1833", "+1844", "+1855", "+1866", "+1877", "+1888"}
_NAME_EXTRACTOR = NameExtractor()


def _extract_name_from_text(text: str, identifier: str) -> str | None:
    """Ask the shared name extractor for a candidate from free-form message text."""
    key_type = "phone_e164" if identifier.startswith("+") else "handle"
    result = _NAME_EXTRACTOR.extract(
        NameExtractionInput(
            text=text,
            from_owner=False,
            hard_keys=(identifier,),
            key_type=key_type,
            channel="people_cli",
            metadata={"allow_email_local_part": False},
        )
    )
    return result.candidates[0].name.value if result.candidates else None


def _classify_phone(phone: str) -> str:
    """Return a human label for a phone number/handle."""
    digits_only = "".join(c for c in phone if c.isdigit())
    if len(digits_only) <= 6:
        return "short code (automated)"
    for prefix in _TOLL_FREE_PREFIXES:
        if phone.startswith(prefix):
            return "toll-free (business)"
    return ""


def _find_imessage_snippets(
    phones: list[str],
    handles: list[str],
    backplane: Any | None,
) -> dict[str, dict[str, str | None]]:
    """Return {identifier: {text, maybe_name}} from the chat DB rolling window.

    The raw inbound message texts come from the backplane (the people package may not open
    chat.db itself); this function keeps the people-domain name-perception. Returns {} when
    no backplane is present (standalone CLI) or the chat DB is absent.
    """
    if backplane is None:
        return {}
    texts_by_ident = backplane.inbound_message_texts(phones + handles, limit=50)
    result: dict[str, dict[str, str | None]] = {}
    for ident, texts in texts_by_ident.items():
        if not texts:
            continue
        last_text = texts[0].strip().replace("\n", " ")
        # Scan all messages for a self-introduction like "Hi, I'm Dave".
        maybe_name: str | None = None
        for t in texts:
            maybe_name = _extract_name_from_text(t, ident)
            if maybe_name:
                break
        result[ident] = {"text": last_text[:120], "maybe_name": maybe_name}
    return result


def _find_calendar_appearances(
    by_type: dict[str, list[dict[str, Any]]],
    backplane: Any | None,
) -> list[dict[str, Any]]:
    """Events where any of this person's emails appeared, via the backplane.

    The people package may not open calendar.db itself — the backplane composition root
    supplies the appearances. Returns [] when no backplane is present or no emails are known.
    """
    emails: list[str] = []
    for id_type in ("email", "calendar_email"):
        for ident in by_type.get(id_type, []):
            emails.append(ident["value"].lower())
    if not emails or backplane is None:
        return []
    return cast("list[dict[str, Any]]", backplane.calendar_appearances(emails))


def _make_engine(db_path: str | None = None) -> PeopleEngine:
    """Open the selected store, preferring a subcommand's explicit path."""
    ctx = click.get_current_context(silent=True)
    options = ctx.find_root().obj if ctx is not None else None
    options = options if isinstance(options, dict) else {}
    db_path = db_path or options.get("db")
    if db_path is None:
        data_dir = DataDir.default()
        data_dir.ensure()
        db_path = data_dir.for_engine("people")
    try:
        engine = PeopleEngine(
            db_path=db_path,
            scan_macos_identity=options.get("scan_macos_identity", False),
            default_phone_region=options.get("phone_region", "US"),
        )
        engine.initialize()
    except (UniversalContactsError, sqlite3.Error) as exc:
        raise click.ClickException(str(exc)) from exc
    return engine


def _resolve_canonical(conn: object, prefix: str) -> str:
    """Resolve a canonical ID prefix to a full ID string.

    Accepts any unambiguous prefix of a canonical UUID. Exits 1 with a clear
    message if zero or multiple records match — callers never see a partial result.
    """
    import sqlite3 as _sqlite3

    assert isinstance(conn, _sqlite3.Connection)
    rows = conn.execute(
        "SELECT id FROM persons WHERE id LIKE ? LIMIT 3",
        (prefix + "%",),
    ).fetchall()
    if len(rows) == 0:
        click.echo(f"No person found with ID prefix: {prefix!r}", err=True)
        sys.exit(1)
    if len(rows) > 1:
        click.echo(
            f"Ambiguous prefix {prefix!r} matches {len(rows)}+ records — use more characters.",
            err=True,
        )
        sys.exit(1)
    return cast(str, rows[0][0])


import contextlib

from universal_contacts.providers import REGISTRY as _PEOPLE_REGISTRY

_PEOPLE_SOURCE_CHOICES = [*list(_PEOPLE_REGISTRY.keys()), "all"]

_COVERAGE_LABELS = {
    "resolved": "resolved / resueltas",
    "geo_only": "geo-only / solo geo",
    "name_poor": "name-poor / sin nombre",
    "stale": "stale / vencidas",
    "failed": "failed / fallidas",
    "degraded": "degraded / degradadas",
}


@click.group("universal-contacts")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--phone-region", envvar="UNIVERSAL_CONTACTS_PHONE_REGION", default="US",
              show_default=True, show_envvar=True, help="Default region for local phone input.")
@click.option("--scan-macos-identity/--no-scan-macos-identity", default=None,
              help="Allow discovery of owner identity signals on this Mac.")
@click.pass_context
def cli(
    ctx: click.Context, db_path: str | None, phone_region: str, scan_macos_identity: bool | None
) -> None:
    """universal-contacts — identity resolution into canonical people."""
    ctx.ensure_object(dict)
    ctx.obj.update(
        db=db_path, phone_region=phone_region,
        scan_macos_identity=(
            env_flag("UNIVERSAL_CONTACTS_SCAN_MACOS_IDENTITY")
            if scan_macos_identity is None else scan_macos_identity
        ),
    )
    # Configure logging only for the standalone entry point.
    if ctx.parent is None:
        from universal_contacts.schemas.config import Config
        from universal_contacts.schemas.observability import setup_logging

        setup_logging(Config.load())


@cli.command("sync")
@click.option(
    "--source",
    type=click.Choice(_PEOPLE_SOURCE_CHOICES, case_sensitive=False),
    default="apple_contacts",
    show_default=True,
    help="Provider to sync (or 'all' to run every registered provider).",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def sync(ctx: click.Context, source: str, as_json: bool) -> None:
    """Sync contacts into the people DB."""
    db_path = ctx.obj.get("db")
    engine = _make_engine(db_path)
    now = datetime.now(tz=UTC)

    sources = list(_PEOPLE_REGISTRY.keys()) if source == "all" else [source]
    results = []
    any_success = False

    for src in sources:
        provider_cls = _PEOPLE_REGISTRY[src]
        provider = provider_cls(
            identity_sink=engine, now=now, default_phone_region=engine.default_phone_region,
        )
        try:
            provider_health = provider.sync()
            any_success = True
            results.append(
                {
                    "source": src,
                    "status": "ok",
                    "contacts_synced": provider_health.records_available,
                }
            )
        except ProviderAuthError as exc:
            msg = str(exc.details.get("user_action", exc)) if exc.details else str(exc)
            click.echo(f"[{src}] Auth error: {msg}", err=True)
            results.append({"source": src, "status": "auth_error", "error": msg})
        except ProviderUnavailableError as exc:
            click.echo(f"[{src}] Unavailable: {exc}", err=True)
            results.append({"source": src, "status": "unavailable", "error": str(exc)})

    if not any_success:
        sys.exit(1)

    engine_health = engine.health()
    result = {
        "status": "ok",
        "source": source,
        "contacts_synced": sum(r.get("contacts_synced", 0) for r in results),
        "person_count": engine_health["person_count"],
        "pending_candidates": engine_health["pending_candidates"],
        "db_path": engine._db_path,
    }

    if as_json:
        click.echo(_jdump(result, False))
    else:
        click.echo(
            f"Synced {result['contacts_synced']} contacts → "
            f"{result['person_count']} persons "
            f"({result['pending_candidates']} pending review)",
        )
        click.echo(f"DB: {result['db_path']}")


@cli.command("reclassify")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def reclassify(db_path: str | None, as_json: bool) -> None:
    """Re-stamp the entity-kind facet (person / organization / service) on every active person.

    Runs the deterministic classifier (role/no-reply mailboxes, SMS shortcodes, org suffixes) over
    all people and persists org/service facets so automated senders are excluded from person
    temperature surfaces. Owner assertions always win and are preserved. Normally this runs after
    every identity-projection beat; this command re-applies it standalone (e.g. when ingest is
    paused) so entity_kind is never left stale.
    """
    engine = _make_engine(db_path)
    counts = engine.reclassify_entity_kinds()
    if as_json:
        click.echo(_jdump(counts))
        return
    click.echo(
        f"Reclassified {counts.get('scanned', 0)} people — "
        f"{counts.get('organization', 0)} organization, {counts.get('service', 0)} service, "
        f"{counts.get('owner_asserted', 0)} owner-asserted (kept)."
    )


def _format_bytes(n: int | None) -> str:
    if n is None:
        return "n/a"
    size = float(n)
    for unit in ("B", "KB", "MB"):
        if size < 1024:
            return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
        size /= 1024
    return f"{size:.1f} GB"


@cli.command("stats")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def stats(db_path: str | None, as_json: bool) -> None:
    """Report per-table rowcounts + on-disk sizes for people.db (no content scan, no PII).

    Sizes come from page/dbstat metadata through the keyed encrypted seam — never a content scan
    (RZI-007/RZI-027). Flags the identity-candidate log when it exceeds its retention bound and
    prints the reclaim command.
    """
    import universal_contacts.storage as _storage

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()
    report = _storage.people_store_stats(conn)
    if as_json:
        click.echo(_jdump(report))
        return
    click.echo(f"people.db — {_format_bytes(report['total_bytes'])} total")
    if not report["dbstat_available"]:
        click.echo("  (dbstat unavailable — per-table sizes reported as n/a)")
    click.echo(f"  {'table':<34} {'rows':>10}  {'size':>10}")
    for row in report["tables"]:
        click.echo(
            f"  {row['table']:<34} {row['rows']:>10}  {_format_bytes(row['size_bytes']):>10}"
        )
    if report["identity_candidate_findings_over_bound"]:
        bound = report["identity_candidate_findings_bound"]
        click.echo(
            f"\n⚠ identity_candidate_findings exceeds its retention bound ({bound} rows). "
            "Run `universal-contacts reclaim` to trim + reclaim disk."
        )
    replay = report["projection_replay"]
    click.echo(
        "\nprojection replay (identity-projection-replay-contract, "
        f"version {replay['projection_version']}):"
    )
    click.echo(
        f"  hits {replay['projection_hits']}  misses {replay['projection_misses']}  "
        f"stale-version {replay['projection_stale_version']}  "
        f"quarantined {replay['projection_quarantined']}  "
        f"resolver-invocations {replay['resolver_invocations']}"
    )
    if replay["projection_last_replayed_at"]:
        click.echo(f"  last replayed at {replay['projection_last_replayed_at']}")


@cli.command("assert-replay")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option(
    "--since",
    default=None,
    help="Only re-assert findings emitted at/after this ISO-8601 stamp.",
)
@click.option(
    "--limit",
    default=200,
    type=int,
    show_default=True,
    help="Maximum number of recent findings to re-assert (bounded smoke).",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def assert_replay(db_path: str | None, since: str | None, limit: int, as_json: bool) -> None:
    """Bounded replay smoke: re-assert recent findings and report aggregate hit/miss counts.

    Loads the newest findings from the durable identity-candidate log and pushes their signals
    back through ``assert_identities``. With a warm projection cache this reports (near-)all
    hits and zero resolver invocations; misses/stale/quarantined counts are visible operational
    debt. Aggregates + timings only — never a name, email, or identifier value (no PII).
    """
    import time

    import universal_contacts.storage as _storage
    from universal_contacts.schemas.evidence import IdentitySignal as _IdentitySignal

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()
    params: list[Any] = []
    where = ""
    if since is not None:
        where = " WHERE emitted_at >= ?"
        params.append(since)
    params.append(max(1, limit))
    rows = conn.execute(
        "SELECT signal_json FROM identity_candidate_findings"
        f"{where} ORDER BY emitted_at DESC, id DESC LIMIT ?",
        params,
    ).fetchall()
    signals = [_IdentitySignal.model_validate_json(str(r[0])) for r in rows]
    started = time.perf_counter()
    resolved = engine.assert_identities(signals) if signals else []
    duration_ms = int((time.perf_counter() - started) * 1000)
    counters = engine.last_replay_counters or {
        "batch": 0,
        "hits": 0,
        "misses": 0,
        "stale_version": 0,
        "quarantined": 0,
        "resolver_invocations": 0,
    }
    result = {
        "reasserted": len(signals),
        "resolved": len(resolved),
        "duration_ms": duration_ms,
        **counters,
        "store": _storage.identity_projection_replay_stats(conn),
    }
    if as_json:
        click.echo(_jdump(result))
        return
    click.echo(
        f"Re-asserted {result['reasserted']} findings in {duration_ms} ms — "
        f"hits {counters['hits']}, misses {counters['misses']}, "
        f"stale-version {counters['stale_version']}, quarantined {counters['quarantined']}, "
        f"resolver invocations {counters['resolver_invocations']}."
    )


@cli.command("reclaim")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option(
    "--max-rows",
    default=None,
    type=int,
    help="Retention bound override for identity_candidate_findings (default: contract bound).",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def reclaim(db_path: str | None, max_rows: int | None, as_json: bool) -> None:
    """Trim the identity-candidate projection log to its bound and VACUUM to reclaim disk.

    The log is a rebuildable projection (RZI-010) — trimming the oldest entries loses no canonical
    identity state. Runs through the keyed encrypted seam (RZI-027); the VACUUM is non-fatal on
    failure (the indexes are the real fix; the reclaim is a bonus).
    """
    import universal_contacts.storage as _storage

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()
    before = _storage.people_store_stats(conn)
    bound = max_rows if max_rows is not None else _storage.IDENTITY_CANDIDATE_FINDINGS_MAX_ROWS
    trimmed = _storage.trim_identity_candidate_findings(conn, max_rows=bound)
    conn.commit()
    vacuumed = _storage.vacuum_store(conn)
    after = _storage.people_store_stats(conn)
    result = {
        "trimmed_findings": trimmed,
        "vacuumed": vacuumed,
        "bytes_before": before["total_bytes"],
        "bytes_after": after["total_bytes"],
        "bytes_reclaimed": before["total_bytes"] - after["total_bytes"],
    }
    if as_json:
        click.echo(_jdump(result))
        return
    click.echo(
        f"Trimmed {trimmed} findings; "
        f"{'VACUUM ok' if vacuumed else 'VACUUM skipped'}. "
        f"{_format_bytes(before['total_bytes'])} → {_format_bytes(after['total_bytes'])} "
        f"(reclaimed {_format_bytes(result['bytes_reclaimed'])})."
    )


@cli.command("resolve")
@click.argument("identifier")
@click.option(
    "--type",
    "id_type",
    default="email",
    type=click.Choice(
        [
            "email",
            "phone_e164",
            "apple_contact_id",
            "github_handle",
            "twitter_handle",
            "linkedin_url",
            "slack_uid",
        ]
    ),
    show_default=True,
    help="Identifier type.",
)
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def resolve(identifier: str, id_type: str, db_path: str | None, as_json: bool) -> None:
    """Resolve an identifier to a person summary."""
    from universal_contacts.schemas.identity import IdentifierType

    engine = _make_engine(db_path)
    canonical = engine.resolve_value(identifier, IdentifierType(id_type))
    if canonical is None:
        if as_json:
            click.echo(_jdump({"identifier": identifier, "person": None}))
        else:
            click.echo(f"No person found for {id_type}:{identifier}")
        return

    person = engine.get_person(canonical)
    if person is None:
        if as_json:
            click.echo(_jdump({"identifier": identifier, "person": None}))
        else:
            click.echo("Canonical ID found but person record missing (DB inconsistency)")
        return

    result = {
        "identifier": identifier,
        "type": id_type,
        "canonical_id": str(person.canonical_id.value),
        "preferred_name": person.preferred_name,
        "identifier_count": len(person.identifiers),
    }
    if as_json:
        click.echo(_jdump(result))
    else:
        click.echo(f"{person.preferred_name}  [{result['canonical_id']}]")
        click.echo(f"  {result['identifier_count']} identifiers")


# Source name → identifier source values mapping
_SOURCE_MAP: dict[str, set[str]] = {
    "contacts": {"apple_contacts", "google_contacts"},
    "calendar": {"apple_calendar", "google_calendar"},
    "mail": {"apple_mail", "apple_mail_sent", "gmail"},
    "slack": {"slack"},
    "imessage": {"imessage"},
}


def _build_person_record(
    cid: str,
    preferred_name: str,
    idents: list[dict[str, Any]],
) -> dict[str, Any]:
    """Build a standardised person dict for list output."""
    emails = list(dict.fromkeys(i["value"] for i in idents if "email" in i["identifier_type"]))
    phones = list(dict.fromkeys(i["value"] for i in idents if i["identifier_type"] == "phone_e164"))
    sources = sorted({i["source"] for i in idents})
    by_type: dict[str, list[dict[str, Any]]] = {}
    for i in idents:
        by_type.setdefault(i["identifier_type"], []).append(
            {"value": i["value"], "source": i["source"]},
        )
    return {
        "canonical_id": cid,
        "preferred_name": preferred_name,
        "emails": emails,
        "phones": phones,
        "identifiers_by_type": by_type,
        "identifier_count": len(idents),
        "sources": sources,
    }


def _apply_search(records: list[dict[str, Any]], search: str) -> list[dict[str, Any]]:
    term = search.lower()
    return [
        r
        for r in records
        if term in r["preferred_name"].lower()
        or any(term in e.lower() for e in r["emails"])
        or any(term in p.lower() for p in r["phones"])
    ]


_REAL_PERSON_TYPES = {
    "email",
    "calendar_email",
    "slack_uid",
    "slack_email",
    "github_handle",
    "linkedin_url",
    "apple_contact_id",
}


def _is_automated(record: dict[str, Any]) -> bool:
    """True if every identifier is a short code, toll-free number, or service handle.

    A record is automated when:
    - it has no identifiers that only real people have (email, slack, github,
      linkedin, apple_contact_id), AND
    - all its phone/handle values are short codes (≤6 digits) or toll-free prefixes
    """
    by_type: dict[str, Any] = record["identifiers_by_type"]
    # If it has any real-person identifier type, never automated
    if any(t in by_type for t in _REAL_PERSON_TYPES):
        return False
    # Collect all phone and handle values
    all_values = [
        ident["value"]
        for t in ("phone_e164", "imessage_handle", "imessage_id", "whatsapp_phone")
        for ident in by_type.get(t, [])
    ]
    if not all_values:
        return False
    return all(
        _classify_phone(v) in ("short code (automated)", "toll-free (business)") or not v
        for v in all_values
    )


def _apply_sort(records: list[dict[str, Any]], sort: str) -> list[dict[str, Any]]:
    if sort == "identifiers":
        return sorted(records, key=lambda r: r["identifier_count"], reverse=True)
    if sort == "email":
        return sorted(records, key=lambda r: r["emails"][0].lower() if r["emails"] else "\xff")
    # default: name
    return sorted(records, key=lambda r: r["preferred_name"].lower())


@cli.command("list")
@click.option("--limit", default=50, show_default=True, help="Max persons to show.")
@click.option(
    "--sort",
    "sort_by",
    default="name",
    type=click.Choice(["name", "email", "identifiers"]),
    help="Sort order. Default: name.",
)
@click.option(
    "--search", default=None, help="Filter by name or email substring (case-insensitive)."
)
@click.option(
    "--source",
    "sources",
    multiple=True,
    type=click.Choice(["contacts", "calendar", "mail", "slack", "imessage"]),
    help="Filter to persons with identifiers from this source. Repeatable.",
)
@click.option(
    "--hide-automated",
    "hide_automated",
    is_flag=True,
    default=False,
    help="Exclude automated senders: short codes (≤6 digits) and toll-free numbers.",
)
@click.option(
    "--calendar-only",
    "calendar_only",
    is_flag=True,
    default=False,
    help="Alias for --source calendar (no contact record). Deprecated.",
)
@click.option(
    "--mail-only",
    "mail_only",
    is_flag=True,
    default=False,
    help="Alias for --source mail (no contact record). Deprecated.",
)
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def list_people(
    cli_ctx: click.Context,
    limit: int,
    sort_by: str,
    search: str | None,
    sources: tuple[str, ...],
    hide_automated: bool,
    calendar_only: bool,
    mail_only: bool,
    db_path: str | None,
    as_json: bool,
) -> None:
    """List all known persons. Supports search, sort, and source filtering."""
    import universal_contacts.storage as _storage

    # Resolve deprecated aliases to --source
    active_sources: set[str] = set(sources)
    if calendar_only:
        active_sources.add("calendar")
    if mail_only:
        active_sources.add("mail")

    effective_db_path = db_path or (cli_ctx.obj.get("db") if cli_ctx.obj else None)
    engine = _make_engine(effective_db_path)
    conn = engine._conn_or_raise()

    # Collect all persons with their identifiers
    all_persons = _storage.get_all_persons(conn)
    records = []
    for row in all_persons:
        idents = _storage.get_identifiers_for_canonical(conn, row["id"])
        records.append(_build_person_record(row["id"], row["preferred_name"], idents))

    # Apply source filter
    if active_sources:
        allowed_src_values: set[str] = set()
        for s in active_sources:
            allowed_src_values.update(_SOURCE_MAP.get(s, {s}))

        # For legacy --calendar-only / --mail-only: exclude contacts
        contact_src_values = _SOURCE_MAP["contacts"]
        require_no_contacts = bool(calendar_only or mail_only) and not sources

        filtered = []
        for r in records:
            src_set = set(r["sources"])
            if not src_set & allowed_src_values:
                continue
            if require_no_contacts and src_set & contact_src_values:
                continue
            filtered.append(r)
        records = filtered

    # Strip automated senders (short codes, toll-free)
    if hide_automated:
        records = [r for r in records if not _is_automated(r)]

    # Apply search
    if search:
        records = _apply_search(records, search)

    # Sort then limit
    records = _apply_sort(records, sort_by)[:limit]

    if as_json:
        click.echo(_jdump(records))
    else:
        # Priority order for displaying identifier types
        _TYPE_ORDER = [
            "email",
            "calendar_email",
            "phone_e164",
            "slack_uid",
            "slack_email",
            "github_handle",
            "linkedin_url",
            "twitter_handle",
            "instagram_handle",
            "apple_contact_id",
            "imessage_handle",
            "imessage_id",
            "whatsapp_phone",
            "teams_uid",
            "notion_uid",
            "zoom_email",
            "url",
            "service_shortcode",
            "system",
        ]

        # Fetch iMessage snippets if any imessage-sourced records are in view
        has_imessage = any("imessage" in r["sources"] for r in records)
        snippets: dict[str, dict[str, str | None]] = {}
        if has_imessage:
            all_phones = [v for r in records for v in r["phones"] if "imessage" in r["sources"]]
            all_handles = [
                ident["value"]
                for r in records
                if "imessage" in r["sources"]
                for ident in r["identifiers_by_type"].get("imessage_handle", [])
                if ident["value"]
            ]
            snippets = _find_imessage_snippets(
                all_phones, all_handles, cli_ctx.obj.get("backplane") if cli_ctx.obj else None
            )

        for r in records:
            cid = r["canonical_id"]
            name = r["preferred_name"]
            srcs = " · ".join(r["sources"]) if r["sources"] else "?"
            click.echo(f"── {name}  [{cid}]  ({srcs})")
            by_type: dict[str, Any] = r["identifiers_by_type"]
            # Show identifiers in priority order, then any remainder
            shown_types = [t for t in _TYPE_ORDER if t in by_type]
            remaining = [t for t in sorted(by_type) if t not in shown_types]
            for id_type in shown_types + remaining:
                label = id_type.replace("_", " ")
                for ident in by_type[id_type]:
                    via = ident["source"]
                    value = ident["value"]
                    is_phone_type = id_type in ("phone_e164", "imessage_handle")
                    tag = _classify_phone(value) if is_phone_type else ""
                    tag_str = f"  [{tag}]" if tag else ""
                    click.echo(f"   {label:<20}  {value}{tag_str}  ({via})")
                    ctx = snippets.get(value)
                    if ctx:
                        if ctx.get("maybe_name"):
                            click.echo(f"   {'maybe name':<20}  {ctx['maybe_name']}")
                        click.echo(f'   {"last msg":<20}  "{ctx["text"]}"')
            click.echo("")
        click.echo(f"{len(records)} persons")


@cli.command("show")
@click.argument("identifier")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option(
    "--include-event-data",
    "include_events",
    is_flag=True,
    default=False,
    help="Cross-reference calendar DB to show events this person attended.",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def show_person(
    ctx: click.Context, identifier: str, db_path: str | None, include_events: bool, as_json: bool
) -> None:
    """Show person details. Use whois to look up a name or nickname."""
    import universal_contacts.storage as _storage
    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()
    is_whois = ctx.info_name == "whois"
    if is_whois:
        person, candidates = engine.lookup_person(identifier)
        if candidates:
            if as_json:
                click.echo(_jdump({"person": None, "candidates": candidates}))
            else:
                click.echo("Multiple matches. Use a canonical ID to pick a person.")
                for candidate in candidates:
                    click.echo(f"  {candidate['preferred_name']} [{candidate['canonical_id']}]")
            return
    else:
        person = engine.find_person(identifier)

    if person is None:
        if as_json:
            click.echo(_jdump({"error": f"No person found for: {identifier}"}))
        else:
            click.echo(f"No person found for: {identifier}", err=True)
        sys.exit(1)

    cid_str = str(person.canonical_id.value)
    details = engine.get_lookup_details(cid_str) if is_whois else None
    variants = details["name_variants"] if details else _storage.get_name_variants(conn, cid_str)

    by_type: dict[str, list[dict[str, Any]]] = {}
    if details:
        for ident in details["identifiers"]:
            kind = ident["identifier_type"]
            by_type.setdefault(kind, []).append(ident)
    else:
        for ident in person.identifiers:
            by_type.setdefault(ident.identifier_type.value, []).append({
                "value": ident.value,
                "source": ident.source,
                "observed_at": ident.observed_at.isoformat(),
            })

    # Cross-reference calendar DB if requested
    calendar_appearances: list[dict[str, Any]] = []
    if include_events:
        calendar_appearances = _find_calendar_appearances(
            by_type, ctx.obj.get("backplane") if ctx.obj else None
        )

    result: dict[str, Any] = {
        "canonical_id": cid_str,
        "preferred_name": person.preferred_name,
        "identifiers": by_type,
        "name_variants": [
            {"variant": v["variant"], "source": v["source"], "count": v["observed_count"]}
            for v in variants
        ],
    }
    if details:
        result["nicknames"] = details["nicknames"]
    if include_events:
        result["calendar_appearances"] = calendar_appearances

    is_owner = _storage.get_owner_id(conn) == cid_str
    facts = details["owner_facts"] if details else engine.get_owner_facts(cid_str)
    result["is_owner"] = is_owner
    result["owner_facts"] = facts
    provenance = engine.get_person_merge_provenance(cid_str)
    result["merge_provenance"] = provenance

    if as_json:
        click.echo(_jdump(result))
    else:
        owner_badge = "  [owner ★]" if is_owner else ""
        click.echo(f"{person.preferred_name}  [{cid_str}]{owner_badge}")
        for id_type, id_list in sorted(by_type.items()):
            for id_rec in id_list:
                value = id_rec.get("normalized_value", id_rec["value"])
                click.echo(f"  {id_type:25s}  {value}  (via {id_rec['source']})")
        if variants:
            click.echo("\n  Name variants:")
            for v in variants:
                click.echo(f"    {v['variant']}  ({v['source']}, seen {v['observed_count']}x)")
        if facts:
            click.echo("\n  Owner facts:")
            for fact in facts:
                peer = fact["other_person_id"] if fact["person_id"] == cid_str else fact["person_id"]
                detail = f" [{peer}]" if peer else ""
                click.echo(f"    {fact['kind']} {fact['value'] or ''}{detail}".rstrip())
        if provenance:
            click.echo("\n  Merge provenance:")
            for merge_event in provenance:
                click.echo(f"    {merge_event['summary']}  [{merge_event['event_id']}]")
        if calendar_appearances:
            click.echo(f"\n  Calendar appearances ({len(calendar_appearances)} events):")
            for app in calendar_appearances:
                click.echo(f"\n  ── {app['start'][:10]}  {app['title'] or '(no title)'}")
                att = app["this_attendee"]
                click.echo(f"     display_name : {att['display_name']!r}")
                click.echo(f"     status       : {att['status']}  organizer={att['is_organizer']}")
                if app["organizer"]:
                    org = app["organizer"]
                    click.echo(f"     organizer    : {org['display_name']!r}  <{org['email']}>")
                if app["location"]:
                    click.echo(f"     location     : {app['location']}")
                if app["meeting_url"]:
                    click.echo(f"     meeting_url  : {app['meeting_url']}")
                if app["notes"]:
                    snippet = app["notes"][:200].replace("\n", " ")
                    click.echo(f"     notes        : {snippet}")
                click.echo("     all attendees:")
                for a in app["all_attendees"]:
                    role = " [org]" if a["is_organizer"] else ""
                    click.echo(f"       {a['display_name']!r}{role}  <{a['email']}>")


@cli.command("dupes")
@click.option(
    "--fuzzy",
    is_flag=True,
    default=False,
    help="Also run name-similarity pass (O(n²), slow on large graphs).",
)
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def dupes(fuzzy: bool, db_path: str | None, as_json: bool) -> None:
    """Surface potential duplicate person records grouped by detection facet."""
    groups = _make_engine(db_path).find_duplicate_groups(fuzzy=fuzzy)

    if as_json:
        click.echo(_jdump(groups))
        return

    if not groups:
        click.echo("No duplicates found.")
        return

    confidence_order = {"HIGH": 0, "MEDIUM": 1, "LOW": 2}
    groups.sort(key=lambda g: confidence_order.get(g["confidence"], 9))

    click.echo(f"{len(groups)} potential duplicate group(s):\n")
    for g in groups:
        badge = {"HIGH": "🔴 HIGH", "MEDIUM": "🟡 MEDIUM", "LOW": "🔵 LOW"}.get(
            g["confidence"], g["confidence"]
        )
        click.echo(f"  [{g['facet']}]  {badge}  match={g['match_value']!r}")
        for m in g["members"]:
            cid = m["canonical_id"]
            name = m["preferred_name"]
            rows = []
            for e in m["emails"]:
                rows.append(f"    [{cid}]  {name:<28}  {e['source']:<20}  email:{e['value']}")
            for p in m["phones"]:
                rows.append(f"    [{cid}]  {name:<28}  {p['source']:<20}  phone:{p['value']}")
            if not rows:
                rows.append(f"    [{cid}]  {name:<28}  {'(no email/phone)'}")
            for row in rows:
                click.echo(row)
        click.echo(f"    → universal-contacts show {g['members'][0]['canonical_id']}")
        click.echo()


@cli.command("quality")
@click.option(
    "--type",
    "issue_type",
    default=None,
    type=click.Choice(["junk_name", "no_email", "single_identifier", "email_as_name"]),
    help="Filter to one issue type.",
)
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def quality(issue_type: str | None, db_path: str | None, as_json: bool) -> None:
    """Surface data quality issues: junk names, no-email, thin records, email-as-name."""
    import universal_contacts.storage as _storage

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()

    issues = _storage.get_quality_issues(conn)
    if issue_type:
        issues = [i for i in issues if i["issue_type"] == issue_type]

    if as_json:
        click.echo(_jdump(issues))
        return

    if not issues:
        click.echo("No quality issues found.")
        return

    by_type: dict[str, int] = {}
    for issue in issues:
        by_type[issue["issue_type"]] = by_type.get(issue["issue_type"], 0) + 1

    type_summary = ", ".join(f"{v} {k}" for k, v in sorted(by_type.items()))
    click.echo(f"{len(issues)} issue(s) found  ({type_summary}):\n")
    for issue in sorted(issues, key=lambda i: (i["issue_type"], i["preferred_name"].lower())):
        click.echo(
            f"  [{issue['canonical_id']}]  {issue['preferred_name']!r}"
            f"  —  {issue['issue_type']}: {issue['description']}",
        )


@cli.command("health")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def health(ctx: click.Context, as_json: bool) -> None:
    """Show people engine health status without running any provider."""
    db_path = ctx.obj.get("db") if ctx.obj else None
    data_dir = DataDir.default()
    effective_path = db_path or data_dir.for_engine("people")

    engine = _make_engine(db_path)
    eng_health = engine.health(check_fts=True)

    # Per-source last_sync_at through the ONE typed engine accessor (F5). A read failure
    # raises loudly — never coerced to "never synced" (the prior bare except reached a
    # nonexistent private attribute and rendered every source null forever).
    heartbeat = engine.source_sync_status(list(_PEOPLE_REGISTRY))
    sources_info = [
        {
            "source": source_name,
            "last_sync_at": ts.isoformat() if (ts := heartbeat[source_name]) else None,
        }
        for source_name in _PEOPLE_REGISTRY
    ]

    result = {
        "status": eng_health["status"],
        "db_path": effective_path,
        "person_count": eng_health["person_count"],
        "pending_candidates": eng_health["pending_candidates"],
        "sources": sources_info,
    }

    result.update(fts=eng_health.get("fts"), fts_available=eng_health.get("fts_available", False))

    if as_json:
        click.echo(_jdump(result, False))
    else:
        click.echo(f"people engine: {result['status']}")
        click.echo(f"  persons:        {result['person_count']}")
        click.echo(f"  pending review: {result['pending_candidates']}")
        click.echo(f"  db:             {effective_path}")
        if result["fts"] is not None:
            fts = result["fts"]
            click.echo(f"  FTS: {fts['missing']} missing, {fts['surplus']} surplus, {fts['stale']} stale")
        else:
            click.echo("  FTS: unavailable")
        click.echo("  sources:")
        for s in sources_info:
            last = s["last_sync_at"] or "never synced"
            click.echo(f"    {s['source']:<20}  {last}")


@cli.command("coverage")
@click.option("--limit", default=25, show_default=True, help="Reserved for output parity.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def coverage(ctx: click.Context, limit: int, as_json: bool) -> None:
    """Show aggregate identity label coverage for the live people DB."""
    db_path = ctx.obj.get("db") if ctx.obj else None
    engine = _make_engine(db_path)
    report = engine.identity_coverage(worklist_limit=limit)
    backplane = ctx.obj.get("backplane") if ctx.obj else None
    if backplane is not None and hasattr(backplane, "identity_residuals"):
        residuals = dict(report.get("residuals", {}))
        residuals.update(backplane.identity_residuals())
        report["residuals"] = residuals
    aggregate_report = {key: value for key, value in report.items() if key != "worklist"}
    if as_json:
        click.echo(_jdump(aggregate_report, False))
        return

    counts = report["counts"]
    click.echo("identity coverage / cobertura de identidad:")
    click.echo(f"  total:       {report['total']}")
    click.echo(f"  {_COVERAGE_LABELS['resolved']:<28} {counts['resolved']}")
    click.echo(f"  {_COVERAGE_LABELS['geo_only']:<28} {counts['geo_only']}")
    click.echo(f"  {_COVERAGE_LABELS['name_poor']:<28} {counts['name_poor']}")
    click.echo(f"  {_COVERAGE_LABELS['stale']:<28} {counts['stale']}")
    click.echo(f"  {_COVERAGE_LABELS['failed']:<28} {counts['failed']}")
    click.echo(f"  {_COVERAGE_LABELS['degraded']:<28} {counts['degraded']}")
    click.echo(f"  named ratio / ratio con nombre: {report['coverage_ratio']:.1%}")
    identity_review = report["identity_review"]
    click.echo("identity review / revisión de identidad:")
    click.echo(
        f"  pending merge candidates / fusiones pendientes: "
        f"{identity_review.get('pending_merge_candidates')}"
    )
    click.echo(f"  vetoed pairs / pares vetados: {identity_review.get('vetoed_pairs')}")
    click.echo(
        f"  unresolved identifiers / identificadores sin resolver: "
        f"{identity_review.get('unresolved_identifiers')}"
    )
    click.echo(
        f"  held opaque identities / identidades opacas retenidas: "
        f"{identity_review.get('held_opaque_identities')}"
    )
    click.echo(
        f"  cross-provider split suspicions / divisiones entre proveedores: "
        f"{identity_review.get('cross_provider_split_suspicions')}"
    )
    residuals = report["residuals"]
    click.echo("identity residuals / residuales de identidad:")
    click.echo(
        f"  WhatsApp group-as-speaker / grupo como remitente: "
        f"{residuals.get('group_as_speaker_count')}"
    )
    click.echo(
        f"  Slack raw UID as name / UID crudo como nombre: "
        f"{residuals.get('slack_raw_uid_name_count')}"
    )
    click.echo(
        f"  phone nodes missing geo / teléfonos sin geo: "
        f"{residuals.get('phone_nodes_missing_geo_label')}"
    )
    click.echo(
        f"  malformed phone identifiers / teléfonos malformados: "
        f"{residuals.get('malformed_phone_identifier_count')}"
    )
    click.echo(
        f"  phone canonical aliases / alias canónicos de teléfono: "
        f"{residuals.get('phone_identifier_alias_count')}"
    )


@cli.command("name-poor")
@click.option("--limit", default=25, show_default=True, help="Maximum rows to show.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def name_poor(ctx: click.Context, limit: int, as_json: bool) -> None:
    """List unresolved/degraded identity-label worklist rows."""
    db_path = ctx.obj.get("db") if ctx.obj else None
    engine = _make_engine(db_path)
    report = engine.identity_coverage(worklist_limit=limit)
    rows = report["worklist"]
    if as_json:
        click.echo(_jdump({"worklist": rows, "total": len(rows)}, False))
        return
    if not rows:
        click.echo("No name-poor identity rows. / No hay identidades sin nombre.")
        return
    click.echo(f"{len(rows)} identity-label worklist rows / filas pendientes de etiqueta:")
    for row in rows:
        label = row["label"] or "no label"
        source = row["label_source"] or "none"
        status = _COVERAGE_LABELS.get(str(row["status"]), str(row["status"]))
        click.echo(
            f"  [{row['canonical_id']}] {status:<28} {label}"
            f"  source/fuente={source} types/tipos={','.join(row['identifier_types']) or 'none'}"
        )


@cli.command("re-enrich")
@click.option("--limit", default=100, show_default=True, help="Maximum phone nodes to process.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def re_enrich(ctx: click.Context, limit: int, as_json: bool) -> None:
    """Run the free phone-enrichment stack over active phone-keyed identities."""
    from universal_contacts.enrichment import PhoneEnrichmentEngine
    from universal_contacts.providers.phone_enrichment import LocalHeuristicsProvider

    db_path = ctx.obj.get("db") if ctx.obj else None
    engine = _make_engine(db_path)
    numbers = engine.list_phone_numbers(limit=limit)
    now = datetime.now(tz=UTC)
    enricher = PhoneEnrichmentEngine(
        db=engine,
        identity_sink=engine,
        providers=[LocalHeuristicsProvider()],
        now=now,
    )
    for number in numbers:
        enricher.enqueue_enrichment(number, [], "people_cli_re_enrich")
    result = {"processed": len(numbers), "limit": limit}
    if as_json:
        click.echo(_jdump(result, False))
    else:
        click.echo(f"processed {len(numbers)} phone-keyed identities")


@cli.command("renormalize-phones")
@click.option("--confirm", is_flag=True, default=False, help="Apply the re-key (default: dry-run).")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def renormalize_phones(ctx: click.Context, confirm: bool, as_json: bool) -> None:
    """Re-key stored phone_e164 identifiers through the single canonical normalizer.

    A documented, idempotent pre-v1 rebuild (RZI-014 #2): historical rows whose key was
    produced by the old hand-rolled regex are re-keyed through normalize_phone_e164 so the
    stored key equals what providers now emit. Idempotent — a second run is a no-op. Without
    --confirm it is a dry-run (reports counts, writes nothing).
    """
    import universal_contacts.storage as _storage

    db_path = ctx.obj.get("db") if ctx.obj else None
    engine = _make_engine(db_path)
    now = datetime.now(tz=UTC)
    conn = engine._conn_or_raise()
    counts = _storage.renormalize_phone_identifiers(conn, now=now, apply=confirm)
    result = {"applied": confirm, **counts}
    if as_json:
        click.echo(_jdump(result, False))
        return
    mode = "applied" if confirm else "dry-run (use --confirm to apply)"
    click.echo(f"phone re-normalization — {mode}:")
    click.echo(f"  scanned:              {counts['scanned']}")
    click.echo(f"  re-keyed:             {counts['rekeyed']}")
    click.echo(f"  collapsed duplicates: {counts['collapsed_duplicates']}")
    click.echo(f"  cross-person splits:  {counts['cross_person_conflicts']}")
    click.echo(f"  unparseable (kept):   {counts['unparseable']}")
    click.echo(f"  already canonical:    {counts['unchanged']}")
    if counts["cross_person_conflicts"]:
        click.echo(
            "  note: cross-person splits share one number across two canonicals — "
            "review and merge with `universal-contacts accept` / `universal-contacts dupes`."
        )


@cli.command("repair-title-names")
@click.option("--confirm", is_flag=True, default=False, help="Apply the repair (default: dry-run).")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def repair_title_names(ctx: click.Context, confirm: bool, as_json: bool) -> None:
    """Remove calendar-title / encoded-blob name pollution from persons.

    A documented, idempotent pre-v1 rebuild: EventKit falls back to the event
    SUMMARY when a participant has no contact card, so meeting titles arrived as
    person names. Deletes polluted name variants, renames affected persons from
    their best remaining evidence, and rejects merge candidates keyed on a
    polluted name. Without --confirm it is a dry-run (counts only, writes nothing).
    """
    import universal_contacts.storage as _storage

    db_path = ctx.obj.get("db") if ctx.obj else None
    engine = _make_engine(db_path)
    now = datetime.now(tz=UTC).isoformat()
    conn = engine._conn_or_raise()
    counts = _storage.repair_title_name_pollution(
        conn, now=now, apply=confirm, fts_available=engine._fts_available
    )
    result = {"applied": confirm, **counts}
    if as_json:
        click.echo(_jdump(result, False))
        return
    mode = "applied" if confirm else "dry-run (use --confirm to apply)"
    click.echo(f"title-name pollution repair — {mode}:")
    click.echo(f"  title variants found:       {counts['title_variants']}")
    click.echo(f"  encoded-blob variants:      {counts['blob_variants']}")
    click.echo(f"  variant rows deleted:       {counts['variant_rows_deleted']}")
    click.echo(f"  persons renamed:            {counts['persons_renamed']}")
    click.echo(f"  persons without a fallback: {counts['persons_unrenameable']}")
    click.echo(f"  merge candidates rejected:  {counts['merge_candidates_rejected']}")


@cli.command("candidates")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def candidates(db_path: str | None, as_json: bool) -> None:
    """List pending merge candidates for review."""
    engine = _make_engine(db_path)
    rows = engine.get_pending_candidates()

    if as_json:
        click.echo(_jdump(rows))
    else:
        if not rows:
            click.echo("No pending merge candidates.")
            return
        click.echo(f"{len(rows)} pending candidates:")
        for row in rows:
            cid = row["id"]
            score = row["score"]
            a = row["a_canonical_id"]
            b = row["b_canonical_id"]
            click.echo(f"  [{cid}] score={score:.3f}  {a} ↔ {b}")


@cli.command("accept")
@click.argument("candidate_id")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def accept(candidate_id: str, db_path: str | None, as_json: bool) -> None:
    """Accept a pending merge candidate."""
    from universal_contacts.errors import CandidateNotFoundError, InvalidCandidateStateError

    engine = _make_engine(db_path)
    try:
        winner = engine.accept_merge(candidate_id, source="cli")
    except CandidateNotFoundError:
        click.echo(f"Candidate not found: {candidate_id}", err=True)
        sys.exit(1)
    except InvalidCandidateStateError as exc:
        click.echo(f"Invalid state: {exc}", err=True)
        sys.exit(1)

    result = {"status": "accepted", "winner_canonical_id": str(winner.value)}
    if as_json:
        click.echo(_jdump(result))
    else:
        click.echo(f"Merged → winner: {winner.value!s}")


@cli.command("reject")
@click.argument("candidate_id")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def reject(candidate_id: str, db_path: str | None, as_json: bool) -> None:
    """Reject a pending merge candidate (inserts veto)."""
    from universal_contacts.errors import CandidateNotFoundError, InvalidCandidateStateError

    engine = _make_engine(db_path)
    try:
        engine.reject_merge(candidate_id)
    except CandidateNotFoundError:
        click.echo(f"Candidate not found: {candidate_id}", err=True)
        sys.exit(1)
    except InvalidCandidateStateError as exc:
        click.echo(f"Invalid state: {exc}", err=True)
        sys.exit(1)

    result = {"status": "rejected", "candidate_id": candidate_id}
    if as_json:
        click.echo(_jdump(result))
    else:
        click.echo(f"Rejected and vetoed: {candidate_id}")


@cli.command("review-queue")
@click.option(
    "--type",
    "queue_type",
    default="all",
    type=click.Choice(["merge", "sphere", "all"], case_sensitive=False),
    show_default=True,
    help="Which queue to show: merge candidates, sphere-uncertain edges, or all.",
)
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
@click.pass_context
def review_queue(ctx: click.Context, queue_type: str, db_path: str | None, as_json: bool) -> None:
    """Show pending items requiring human review (merge candidates and sphere-uncertain edges)."""
    import universal_contacts.storage as _storage

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()
    engine._get_now()

    rows: list[dict[str, Any]] = []

    if queue_type in ("merge", "all"):
        candidates = _storage.get_pending_candidates(conn)
        for c in candidates:
            full = _storage.get_merge_candidate(conn, c["id"]) or c
            evidence_log = full.get("evidence_log") or []
            from datetime import datetime as _dt

            try:
                created = _dt.fromisoformat(c["created_at"])
                days_pending = (datetime.now(UTC) - created).days
            except (ValueError, TypeError):
                days_pending = 0
            fm_verdicts = [e for e in evidence_log if e.get("kind") == "fm_verdict"]
            fm_summary = f"{len(fm_verdicts)} FM verdict(s)" if fm_verdicts else "no FM"
            rows.append(
                {
                    "queue": "merge",
                    "id": c["id"],
                    "a_canonical_id": c["a_canonical_id"],
                    "b_canonical_id": c["b_canonical_id"],
                    "score": c["score"],
                    "evidence_count": len(evidence_log),
                    "days_pending": days_pending,
                    "fm_summary": fm_summary,
                }
            )

    if queue_type in ("sphere", "all"):
        # Sphere-uncertain edges are owned by the relationship engine. The people CLI may
        # not open relationships.db itself (backplane-boundary-contract) — the composition
        # root supplies them name-resolved via ctx.obj['backplane']. When absent (standalone
        # `people` console-script) the sphere queue requires a host integration.
        backplane = ctx.obj.get("backplane") if ctx.obj else None
        if backplane is None:
            if queue_type == "sphere":
                click.echo(
                    "Sphere review needs the relationship graph. "
                    "Run under the backplane: `universal-contacts review-queue --type sphere`.",
                    err=True,
                )
        else:
            for item in backplane.sphere_uncertain_items():
                rows.append(
                    {
                        "queue": "sphere",
                        "b_canonical_id": item.source_id,
                        "name": item.subject_description,
                        "sphere": "",
                        "sphere_confidence": item.engine_confidence,
                        "sphere_note": item.evidence_summary,
                    }
                )

    if as_json:
        click.echo(_jdump(rows))
    else:
        if not rows:
            click.echo("No items pending review.")
            return
        merge_rows = [r for r in rows if r["queue"] == "merge"]
        sphere_rows = [r for r in rows if r["queue"] == "sphere"]
        if merge_rows:
            click.echo(f"\nMerge candidates ({len(merge_rows)}):")
            click.echo(f"  {'ID':36}  {'Score':5}  {'Ev':3}  {'Days':4}  FM")
            for r in merge_rows:
                click.echo(
                    f"  {r['id']:36}  {r['score']:.3f}  {r['evidence_count']:3}"
                    f"  {r['days_pending']:4}  {r['fm_summary']}"
                )
        if sphere_rows:
            click.echo(f"\nSphere-uncertain edges ({len(sphere_rows)}):")
            click.echo(f"  {'Name':30}  {'Sphere':10}  {'Conf':5}  Note")
            for r in sphere_rows:
                conf = r.get("sphere_confidence", 0.0)
                click.echo(
                    f"  {r.get('name', r['b_canonical_id'])[:30]:30}  "
                    f"{r.get('sphere', ''):10}  "
                    f"{conf:.2f}   "
                    f"{r.get('sphere_note', '')}"
                )


@cli.command("merge")
@click.argument("candidate_id")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def merge(candidate_id: str, db_path: str | None, as_json: bool) -> None:
    """Accept and merge a pending merge candidate."""
    from universal_contacts.errors import CandidateNotFoundError, InvalidCandidateStateError

    engine = _make_engine(db_path)
    try:
        winner = engine.accept_merge(candidate_id, source="cli")
    except CandidateNotFoundError:
        click.echo(f"Candidate not found: {candidate_id}", err=True)
        sys.exit(1)
    except InvalidCandidateStateError as exc:
        click.echo(f"Invalid state: {exc}", err=True)
        sys.exit(1)

    result = {"status": "merged", "winner_canonical_id": str(winner.value)}
    if as_json:
        click.echo(_jdump(result))
    else:
        click.echo(f"Merged → winner: {winner.value!s}")


@cli.command("rescore-candidates")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option(
    "--apply",
    "apply",
    is_flag=True,
    default=False,
    help="Write the result. Without it nothing changes (dry run).",
)
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def rescore_candidates(db_path: str | None, apply: bool, as_json: bool) -> None:
    """Re-score pending review candidates with the current match model.

    Candidates queued by an older scorer that the current one would not queue are retired as
    'superseded' (history kept). Dry run unless --apply. Never merges anyone.
    """
    engine = _make_engine(db_path)
    summary = engine.rescore_merge_candidates(apply=apply)
    if as_json:
        click.echo(_jdump(summary))
        return
    verb = "Retired" if apply else "Would retire"
    click.echo(
        f"{verb} {summary['retired']} of {summary['legacy']} legacy candidates "
        f"({summary['kept']} still earn review; {summary['pending']} pending in all)."
    )
    for level, count in sorted(summary["retired_by_name_level"].items()):
        click.echo(f"  {level}: {count}")
    if not apply:
        click.echo("Dry run — pass --apply to write.")


@cli.command("rescore")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def rescore(db_path: str | None, as_json: bool) -> None:
    """Re-evaluate all person pairs and queue deterministic name-collision review candidates.

    Catches split records created before the current merge logic was wired.
    Name-only evidence never auto-merges distinct canonicals; it surfaces candidates for review.
    """
    import universal_contacts.storage as _storage
    from universal_contacts.resolution import generate_name_collision_merge_candidates

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()
    now = engine._get_now()

    persons = _storage.get_all_persons_for_rescore(conn)
    n = len(persons)
    with conn:
        summary = generate_name_collision_merge_candidates(conn, now)

    result = {
        "persons_evaluated": n,
        "pairs_above_threshold": summary["pairs_evaluated"],
        "merged": 0,
        "queued": summary["inserted"],
        "near_miss_logged": 0,
        "merges": [],
        "candidate_generation": summary,
    }

    if as_json:
        click.echo(_jdump(result))
    else:
        click.echo(
            f"\nRescored {n} persons ({summary['pairs_evaluated']} pairs above threshold) — "
            f"{summary['inserted']} queued, 0 merged",
        )


@cli.command("rebuild")
@click.option("--yes", "confirmed", is_flag=True, default=False, help="Skip confirmation prompt.")
@click.option("--db", "db_path", default=None, help="Override DB path.")
def rebuild(confirmed: bool, db_path: str | None) -> None:
    """Flush all person data and prepare for a clean re-sync.

    Deletes all persons, identifiers, merge history, and candidates.
    Run 'universal-contacts sync' after to rebuild from sources.
    """
    import universal_contacts.storage as _storage

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()

    person_count = _storage.count_persons(conn)
    identifier_count = _storage.count_identifiers(conn)

    if not confirmed:
        click.echo(
            f"This will delete {person_count} persons and {identifier_count} identifiers "
            f"and ALL merge history.",
        )
        answer = click.prompt("Type 'yes' to continue", default="no")
        if answer.strip().lower() != "yes":
            click.echo("Aborted.")
            return

    with conn:
        # Delete in FK-safe order
        for table in (
            "merge_candidates",
            "soft_match_log",
            "merge_log",
            "name_variants",
            "merge_veto",
            "identifiers",
            "persons",
        ):
            conn.execute(f"DELETE FROM {table}")

        # Clear FTS if available (table may not exist on older DBs)
        with contextlib.suppress(sqlite3.OperationalError):
            conn.execute("DELETE FROM persons_fts")

    conn.execute("VACUUM")

    click.echo(f"Flushed {person_count} persons, {identifier_count} identifiers.")
    click.echo("Run 'universal-contacts sync' to rebuild from sources.")


@cli.command("history")
@click.argument("canonical_id")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def history(canonical_id: str, db_path: str | None, as_json: bool) -> None:
    """Show full merge provenance for a person.

    CANONICAL_ID may be a canonical ID or prefix (a merged-away person's too), an email, a
    phone, or an exact name. Displays every merge this person was party to — who was
    absorbed, when, by what, with what confidence — and each event's ID. Pass an event ID
    marked [undoable] to 'universal-contacts undo-merge' to reverse that merge exactly;
    'universal-contacts split' carves selected identifiers off instead.
    """
    import universal_contacts.storage as _storage
    from universal_contacts.errors import AmbiguousReferenceError, PersonNotFoundError

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()

    try:
        cid = engine.require_person_id(canonical_id)
    except AmbiguousReferenceError as exc:
        raise click.ClickException(str(exc)) from exc
    except PersonNotFoundError:
        # A merged-away person is not an active reference, but their history is the point.
        cid = _resolve_canonical(conn, canonical_id)
    person = _storage.get_person(conn, cid)
    name = person["preferred_name"] if person else cid

    rows = engine.get_merge_history_for_person(cid)

    if as_json:
        click.echo(_jdump(rows))
        return

    if not rows:
        click.echo(f"No merge history for [{cid[:8]}…] {name}")
        return

    click.echo(f"Merge history for [{cid[:8]}…] {name}\n")
    for row in rows:
        date = row["merged_at"][:10]
        mtype = (row["merge_type"] or "unknown").ljust(10)
        conf = f"score={row['confidence']:.3f}" if row["confidence"] is not None else "score=—    "
        if row["merged_into_canonical_id"] == cid:
            direction = f"absorbed [{row['merged_from_canonical_id'][:8]}…]"
        else:
            direction = f"absorbed into [{row['merged_into_canonical_id'][:8]}…]"
        click.echo(f"  {date}  {mtype}  {conf}  {direction}")
        click.echo(f"             reason: {row['reason']}")
        status = (
            "  [undone]" if row["undone_by_event_id"] else "  [undoable]" if row["can_undo"] else ""
        )
        click.echo(
            f"             event: {row['event_id']}  source: {row['source'] or '—'}{status}"
        )
        if row["identifiers_moved"] is not None:
            click.echo(f"             identifiers_moved: {row['identifiers_moved']}")
        snapshot = row["contact_ids_snapshot"]
        if snapshot:
            click.echo(f"             contact_ids: {', '.join(snapshot)}")


@cli.command("merges")
@click.option("--person", "reference", default=None, help="Only merges in this person's lineage.")
@click.option("--limit", default=20, show_default=True, help="Max merge events to show.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def merges_cmd(reference: str | None, limit: int, as_json: bool) -> None:
    """List recent merges, newest first: who was merged into whom, by what, and its status.

    Use an event ID with 'universal-contacts undo-merge' to reverse that merge.
    """
    engine = _make_engine()
    try:
        merges = engine.list_merges(reference, limit=limit)
    except UniversalContactsError as exc:
        raise click.ClickException(str(exc)) from exc
    if as_json:
        click.echo(_jdump(merges))
        return
    if not merges:
        click.echo("No merges recorded.")
        return
    for merge_event in merges:
        status = "undone" if merge_event["undone_by_event_id"] else "active"
        absorbed, survivor = merge_event["absorbed"], merge_event["survivor"]
        click.echo(
            f"{merge_event['event_id']}  {str(merge_event['merged_at'])[:10]}  "
            f"{(merge_event['merge_type'] or 'unknown'):<16}  "
            f"{(merge_event['source'] or '—'):<16}  {status}"
            f"{'  [undoable]' if merge_event['can_undo'] else ''}"
        )
        click.echo(
            f"    {absorbed['preferred_name'] or absorbed['canonical_id']} -> "
            f"{survivor['preferred_name'] or survivor['canonical_id']}  ({merge_event['reason']})"
        )


@cli.command("undo-merge")
@click.argument("event_id")
@click.option("--reason", default="Owner undid merge", show_default=True, help="Why (recorded).")
@click.option("--yes", is_flag=True, help="Undo without asking (scripts).")
@click.option("--json", "as_json", is_flag=True, help="Output JSON.")
def undo_merge_cmd(event_id: str, reason: str, yes: bool, as_json: bool) -> None:
    """Undo one merge exactly, after showing what will be restored.

    EVENT_ID comes from 'universal-contacts merges' or 'history'. The merged-away person
    returns with exactly the identifiers that came from them; the two are then marked as
    different people so a later import does not merge them again.
    """
    engine = _make_engine()
    try:
        preview = engine.preview_undo(event_id)
        if preview["blocked"]:
            actions = "".join(f"\n  {c['code']}: {c['user_action']}" for c in preview["conflicts"])
            raise click.ClickException(f"Not undone: {preview['blocked']}{actions}")
        if not as_json:
            click.echo(preview["summary"])
            for identifier in preview["identifiers_returning"]:
                click.echo(f"    returns: {identifier}")
        if not yes and not click.confirm("Undo this merge?", default=False):
            raise click.ClickException("Not undone.")
        result = engine.undo_merge(
            event_id, preview["confirmation_token"], source="cli", reason=reason
        )
    except UniversalContactsError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(
        _jdump(result)
        if as_json
        else f"Undone. Restored {result['restored_canonical_id']} "
        f"({result['identifiers_restored']} identifier(s)); undo event {result['undo_event_id']}"
    )


@cli.command("split")
@click.argument("canonical_id")
@click.argument("contact_ids", nargs=-1, required=True)
@click.option("--identifier-rows", is_flag=True, help="Interpret arguments as identifier row IDs.")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output JSON.")
def split_cmd(
    canonical_id: str,
    contact_ids: tuple[str, ...],
    db_path: str | None,
    as_json: bool,
    identifier_rows: bool,
) -> None:
    """Peel source contact IDs off a canonical into a new separate person.

    Use 'universal-contacts history <id>' first to see which contact_ids were merged
    in and what you'd be splitting off. Automatically inserts veto pairs so
    the split records will not re-merge on the next rescore or sync.

    Example:
        universal-contacts split cb5ddaba apple_contact_id_abc123

    """
    from universal_contacts.errors import InvalidSplitError, PersonNotFoundError

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()

    cid = _resolve_canonical(conn, canonical_id)

    try:
        if identifier_rows:
            new_id, _ = engine.merge_persons_split_person(
                cid, list(contact_ids), "Owner split", "cli", strict=True,
            )
        else:
            new_id = engine.split_person(cid, list(contact_ids))
    except PersonNotFoundError:
        click.echo(f"No person found with canonical ID: {cid}", err=True)
        sys.exit(1)
    except InvalidSplitError as exc:
        click.echo(f"Cannot split: {exc}", err=True)
        sys.exit(1)

    result = {
        "original_id": cid,
        "new_id": new_id,
        "split_contact_ids": list(contact_ids),
        "veto_inserted": True,
    }

    if as_json:
        click.echo(_jdump(result))
    else:
        click.echo(f"Split off → new canonical [{new_id[:8]}…]")
        click.echo("Veto inserted — will not re-merge on rescore/sync")


# ── correct ───────────────────────────────────────────────────────────────────


@cli.command("correct")
@click.argument("person_id")
@click.argument("field", type=click.Choice(["preferred_name"]))
@click.argument("value")
@click.option("--reason", required=True, help="Reason for this correction.")
@click.option("--source", default="admin", show_default=True, help="Source label for audit.")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output as JSON.")
def correct_cmd(
    person_id: str,
    field: str,
    value: str,
    reason: str,
    source: str,
    db_path: str | None,
    as_json: bool,
) -> None:
    """Apply a field correction to a person."""
    from universal_contacts.errors import PersonNotFoundError

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()
    cid = _resolve_canonical(conn, person_id)
    try:
        correction_id = engine.correct_person(cid, field, value, reason, source)
    except PersonNotFoundError as exc:
        click.echo(f"Error: {exc}", err=True)
        sys.exit(1)

    if as_json:
        click.echo(_jdump({"correction_id": correction_id}))
    else:
        click.echo(f"Corrected: {correction_id}")


# ── add-identifier ────────────────────────────────────────────────────────────


@cli.command("add-identifier")
@click.argument("person_id")
@click.argument(
    "identifier_type",
    type=click.Choice(["email", "phone_e164", "slack_uid", "github_handle", "linkedin_url"]),
)
@click.argument("value")
@click.option("--reason", required=True, help="Reason for adding this identifier.")
@click.option("--source", default="admin", show_default=True, help="Source label for audit.")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output as JSON.")
def add_identifier_cmd(
    person_id: str,
    identifier_type: str,
    value: str,
    reason: str,
    source: str,
    db_path: str | None,
    as_json: bool,
) -> None:
    """Add an identifier to a person."""
    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()
    cid = _resolve_canonical(conn, person_id)
    try:
        correction_id = engine.add_identifier(cid, identifier_type, value, reason, source)
    except UniversalContactsError as exc:
        raise click.ClickException(str(exc)) from exc

    if as_json:
        click.echo(_jdump({"correction_id": correction_id}))
    else:
        click.echo(f"Added: {correction_id}")


# ── name-variants ─────────────────────────────────────────────────────────────


@cli.command("name-variants")
@click.argument("canonical_id")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output as JSON.")
def name_variants_cmd(canonical_id: str, db_path: str | None, as_json: bool) -> None:
    """Show all observed name variants for a person, sorted by frequency."""
    import universal_contacts.storage as _storage

    engine = _make_engine(db_path)
    conn = engine._conn_or_raise()
    cid = _resolve_canonical(conn, canonical_id)
    rows = _storage.get_name_variants(conn, cid)

    if as_json:
        click.echo(
            _jdump(
                [
                    {"name": r["variant"], "source": r["source"], "count": r["observed_count"]}
                    for r in rows
                ]
            )
        )
        return

    if not rows:
        click.echo("No name variants found.")
        return

    click.echo(f"{'Name':<30}  {'Source':<20}  {'Count':>5}")
    click.echo("-" * 60)
    for r in rows:
        click.echo(f"{r['variant']:<30}  {r['source']:<20}  {r['observed_count']:>5}")


# ── corrections ───────────────────────────────────────────────────────────────


@cli.command("corrections")
@click.option(
    "--entity-id", "entity_canonical_id", default=None, help="Filter by canonical person ID."
)
@click.option("--limit", default=50, show_default=True, help="Max rows to return.")
@click.option("--offset", default=0, show_default=True, help="Row offset for pagination.")
@click.option("--db", "db_path", default=None, help="Override DB path.")
@click.option("--json", "as_json", is_flag=True, default=False, help="Output as JSON.")
def corrections_cmd(
    entity_canonical_id: str | None,
    limit: int,
    offset: int,
    db_path: str | None,
    as_json: bool,
) -> None:
    """Show the people correction audit log."""
    engine = _make_engine(db_path)
    rows = engine.read_corrections(
        entity_canonical_id=entity_canonical_id, limit=limit, offset=offset
    )

    if as_json:
        click.echo(_jdump(rows))
        return

    if not rows:
        click.echo("No corrections found.")
        return

    click.echo(
        f"{'ID':<10}  {'Type':<16}  {'Entity':<38}  {'Field':<16}  {'New value':<20}  {'Applied'}"
    )
    click.echo("-" * 100)
    for r in rows:
        rid = str(r["correction_id"])[:8]
        kind = str(r["correction_type"] or "")[:16]
        eid = str(r["entity_canonical_id"] or "")[:36]
        field = str(r["field"] or "")[:16]
        new_val = str(r["new_value"] or "")[:18]
        applied = str(r["applied_at"] or "")[:10]
        click.echo(f"{rid:<10}  {kind:<16}  {eid:<38}  {field:<16}  {new_val:<20}  {applied}")


@cli.command("search")
@click.argument("query")
@click.option("--limit", type=click.IntRange(min=1), default=10, show_default=True)
@click.option("--json", "as_json", is_flag=True)
def search_people(query: str, limit: int, as_json: bool) -> None:
    """Search by name, alias, or identifier."""
    people = _make_engine().search(query, limit)
    if as_json:
        click.echo(_jdump([person.model_dump(mode="json") for person in people]))
    else:
        for person in people:
            click.echo(f"{person.preferred_name} [{person.canonical_id}]")


@cli.command("import")
@click.argument("path", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--format", "format", type=click.Choice(["json", "csv", "vcard"]))
@click.option("--source", default="file_import", show_default=True)
def import_cmd(path: Path, format: ContactFormat | None, source: str) -> None:
    """Import a CSV, JSON, or vCard file."""
    if format is None:
        format = {".json": "json", ".csv": "csv", ".vcf": "vcard", ".vcard": "vcard"}.get(
            path.suffix.lower()
        )
    if format is None:
        raise click.UsageError("Supply --format json, csv, or vcard for this file.")
    engine = _make_engine()
    try:
        result = import_contacts(
            engine, path.read_text(encoding="utf-8-sig"), format,
            source=source, now=engine._get_now_dt(), default_phone_region=engine.default_phone_region,
        )
    except (OSError, UnicodeError, UniversalContactsError, sqlite3.Error) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(_jdump(result))


@cli.command("export")
@click.option("--format", "format", type=click.Choice(["json", "csv", "vcard"]),
              default="json", show_default=True)
def export_cmd(format: ContactFormat) -> None:
    """Write active contacts to standard output."""
    try:
        result = export_contacts(_make_engine().get_all_known(), format)
    except UniversalContactsError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(result, nl=not result.endswith("\n"))


@cli.command("same-person")
@click.argument("person_a")
@click.argument("person_b")
@click.option("--yes", is_flag=True, help="Merge without asking (scripts).")
@click.option(
    "--override-veto",
    is_flag=True,
    help="Merge even though you marked these as different people or un-merged them before.",
)
@click.option("--json", "as_json", is_flag=True, help="Output JSON.")
def same_person_cmd(
    person_a: str, person_b: str, yes: bool, override_veto: bool, as_json: bool
) -> None:
    """Merge two people you know are the same, after showing what will happen.

    PERSON_A and PERSON_B may be a canonical ID, email, phone, or exact name or alias.
    """
    from universal_contacts.same_person import confirm_merge, preview_merge

    engine = _make_engine()
    try:
        preview = preview_merge(engine, person_a, person_b, override_veto=override_veto)
        if preview["blocked"]:
            raise click.ClickException(f"Not merged: {preview['blocked']}")
        if not as_json:
            click.echo(preview["summary"])
            for role in ("keep", "merge"):
                person = preview[role]
                click.echo(f"  {role + ':':<6} {person['preferred_name']}  [{person['canonical_id']}]")
            for identifier in preview["identifiers_moving"]:
                click.echo(f"    moves: {identifier}")
        if not yes and not click.confirm("Merge them?", default=False):
            raise click.ClickException("Not merged.")
        result = confirm_merge(
            engine,
            person_a,
            person_b,
            preview["confirmation_token"],
            source="cli",
            override_veto=override_veto,
        )
    except UniversalContactsError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(_jdump(result) if as_json else f"Merged into {result['canonical_id']}")


@cli.command("set-owner")
@click.argument("reference")
@click.option("--confirm", is_flag=True, help="Confirm this change of owner.")
def set_owner(reference: str, confirm: bool) -> None:
    """Confirm an active canonical person as the owner."""
    if not confirm:
        raise click.UsageError("Use --confirm to set the owner.")
    engine = _make_engine()
    try:
        canonical_id = CanonicalID(value=UUID(engine.require_person_id(reference)))
        owner = engine.confirm_owner(canonical_id)
    except UniversalContactsError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(str(owner))


@cli.command("whoami")
@click.option("--json", "as_json", is_flag=True)
def whoami(as_json: bool) -> None:
    """Show the confirmed owner and any discovered owner candidates."""
    engine = _make_engine()
    owner = engine.get_confirmed_owner()
    candidates = engine.get_owner_candidates()
    result = {
        "canonical_id": str(owner) if owner else None,
        "candidates": [c.model_dump(mode="json") for c in candidates],
    }
    if as_json:
        click.echo(_jdump(result))
    elif owner:
        click.echo(str(owner))
    else:
        click.echo("No confirmed owner.")
        for candidate in candidates:
            label = candidate.display_name or candidate.email or candidate.source
            click.echo(f"  {label} [{candidate.canonical_id or candidate.email or candidate.source}]")


@cli.command("assert")
@click.argument("kind", type=click.Choice(["alias", "relationship", "not_same"]), required=False)
@click.argument("reference", required=False)
@click.option("--value", default="", help="Alias text or relationship label.")
@click.option("--other", help="Second person's canonical ID, email, or phone.")
@click.option("--db", "db_path", help="Override DB path.")
@click.option("--since", hidden=True)
@click.option("--limit", type=int, default=200, hidden=True)
@click.option("--json", "as_json", is_flag=True)
@click.pass_context
def assert_fact_cmd(
    ctx: click.Context, kind: str | None, reference: str | None, value: str, other: str | None,
    db_path: str | None, since: str | None, limit: int, as_json: bool,
) -> None:
    """Record an explicit alias, relationship, or distinct-person fact."""
    if kind is None and reference is None and not value and other is None:
        ctx.invoke(assert_replay, db_path=db_path, since=since, limit=limit, as_json=as_json)
        return
    if kind is None or reference is None:
        raise click.UsageError("Specify the fact kind and person.")
    engine = _make_engine(db_path)
    try:
        correction_id = engine.assert_fact(
            kind, engine.require_person_id(reference), value=value, source="cli",
            other_person_id=engine.require_person_id(other) if other is not None else None,
        )
    except UniversalContactsError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(_jdump({"correction_id": correction_id}) if as_json else correction_id)


@cli.command("reindex")
@click.option("--json", "as_json", is_flag=True)
def reindex(as_json: bool) -> None:
    """Repair the people search index from the canonical records."""
    try:
        count = _make_engine().reindex()
    except (UniversalContactsError, sqlite3.Error) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(_jdump({"indexed": count}) if as_json else f"Indexed {count} people.")


@cli.command("mcp")
@click.option("--read-only", is_flag=True, help="Expose only contact lookup and review tools.")
def mcp_cmd(read_only: bool) -> None:
    """Start the MCP server over standard input and output."""
    from universal_contacts.mcp_server import create_server

    create_server(_make_engine(), read_only=read_only).run(transport="stdio")


cli.add_command(show_person, "whois")
cli.add_command(review_queue, "review")
cli.add_command(reject, "veto")
