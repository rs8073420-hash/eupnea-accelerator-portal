"""
Durable CRM & Listing Persistence Engine for Eupnea AI Workplace.

Solves Render Free Tier ephemeral filesystem resets via 3 layers:
1. Optional PostgreSQL backend (DATABASE_URL / POSTGRES_URL / SUPABASE_DB_URL -> Neon/Supabase/Render Postgres)
2. Atomic SQLite WAL checkpoint + local JSON snapshot fallback (crm_durable_state.json)
3. Field-level non-destructive reconcile / export-backup / restore APIs for client & team ledger recovery
"""

import os
import json
import sqlite3
from datetime import datetime
from typing import Any, Dict, List

try:
    import psycopg2
    import psycopg2.extras
    HAS_PSYCOPG2 = True
except Exception:
    HAS_PSYCOPG2 = False


CRM_SYNC_FIELDS = (
    "status",
    "submitted_url",
    "profile_status",
    "profile_managed_by",
    "profile_url",
    "profile_last_checked",
    "new_registration",
    "new_registration_count",
    "last_registration_at",
    "crm_action_needed",
    "crm_next_action",
    "crm_notes",
    "primary_benefit",
    "listing_method",
    "qualification_status",
    "qualification_notes",
    "reviewed_by",
    "reviewed_at",
)

# Text fields that must NEVER be blanked by stale/empty server baseline rows
NON_DESTRUCTIVE_TEXT_FIELDS = (
    "profile_status",
    "profile_managed_by",
    "profile_url",
    "submitted_url",
    "crm_next_action",
    "crm_notes",
    "primary_benefit",
    "listing_method",
    "qualification_status",
    "qualification_notes",
    "reviewed_by",
)

CUSTOM_PLATFORM_FIELDS = (
    "name",
    "domain",
    "url",
    "form_url",
    "category",
    "score",
    "tier",
    "high_level_category",
    "submission_mode",
    "is_core_target",
    "is_registration_hub",
)


def _utc_now_str() -> str:
    return datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")


def _get_pg_dsn() -> str:
    for env_name in ("DATABASE_URL", "POSTGRES_URL", "POSTGRESQL_URL", "NEON_DATABASE_URL", "SUPABASE_DB_URL"):
        dsn = (os.environ.get(env_name) or "").strip()
        if dsn:
            if dsn.startswith("postgres://"):
                dsn = "postgresql://" + dsn[len("postgres://"):]
            return dsn
    return ""


def is_postgres_enabled() -> bool:
    return bool(_get_pg_dsn() and HAS_PSYCOPG2)


def get_persistence_status(db_path: str) -> Dict[str, Any]:
    snapshot_path = _snapshot_path(db_path)
    pg_ok = is_postgres_enabled()
    return {
        "storage_mode": "postgresql+sqlite" if pg_ok else "sqlite+durable_reconcile",
        "postgres_connected": pg_ok,
        "snapshot_file_exists": os.path.exists(snapshot_path),
    }


def _snapshot_path(db_path: str) -> str:
    return os.path.join(os.path.dirname(db_path), "crm_durable_state.json")


def checkpoint_sqlite(conn: sqlite3.Connection) -> None:
    try:
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE);")
    except Exception:
        pass


_PG_SCHEMA_DSN = ""


def _ensure_pg_schema(force: bool = False) -> None:
    global _PG_SCHEMA_DSN
    dsn = _get_pg_dsn()
    if not dsn or not HAS_PSYCOPG2:
        return
    if not force and _PG_SCHEMA_DSN == dsn:
        return
    conn = psycopg2.connect(dsn, connect_timeout=10)
    try:
        with conn.cursor() as cur:
            cur.execute("""
                CREATE TABLE IF NOT EXISTS eupnea_crm_overrides (
                    domain_key TEXT PRIMARY KEY,
                    platform_id INTEGER,
                    name TEXT DEFAULT '',
                    payload_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
            """)
        conn.commit()
        _PG_SCHEMA_DSN = dsn
    finally:
        conn.close()


def _upsert_pg_batch(items: List[tuple]) -> None:
    """Upserts deduplicated (domain_key, platform_id, name, payload_json, updated_at) rows in a single Postgres roundtrip."""
    dsn = _get_pg_dsn()
    if not dsn or not HAS_PSYCOPG2 or not items:
        return
    dedup: Dict[str, tuple] = {}
    for row_tuple in items:
        dedup[row_tuple[0]] = row_tuple
    unique_items = list(dedup.values())

    for attempt in range(2):
        try:
            _ensure_pg_schema(force=(attempt > 0))
            conn = psycopg2.connect(dsn, connect_timeout=10)
            try:
                with conn.cursor() as cur:
                    psycopg2.extras.execute_values(
                        cur,
                        """
                        INSERT INTO eupnea_crm_overrides (domain_key, platform_id, name, payload_json, updated_at)
                        VALUES %s
                        ON CONFLICT (domain_key) DO UPDATE SET
                            platform_id = EXCLUDED.platform_id,
                            name = EXCLUDED.name,
                            payload_json = EXCLUDED.payload_json,
                            updated_at = EXCLUDED.updated_at;
                        """,
                        unique_items,
                        page_size=250,
                    )
                conn.commit()
                return
            finally:
                conn.close()
        except Exception as e:
            if attempt == 0 and "eupnea_crm_overrides" in str(e):
                continue
            print(f"Postgres CRM batch upsert notice: {e}")
            return


def _upsert_pg_override(domain_key: str, platform_id: int, name: str, payload: Dict[str, Any], updated_at: str) -> None:
    _upsert_pg_batch([(domain_key, platform_id, name, json.dumps(payload), updated_at)])


def _fetch_all_pg_overrides() -> List[Dict[str, Any]]:
    dsn = _get_pg_dsn()
    if not dsn or not HAS_PSYCOPG2:
        return []
    try:
        _ensure_pg_schema()
        conn = psycopg2.connect(dsn, connect_timeout=10)
        try:
            with conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
                cur.execute("SELECT domain_key, platform_id, name, payload_json, updated_at FROM eupnea_crm_overrides;")
                rows = cur.fetchall()
            out = []
            for r in rows:
                p = json.loads(r["payload_json"])
                p["domain_key"] = r["domain_key"]
                p["platform_id"] = r["platform_id"]
                p["name"] = r["name"]
                p["updated_at"] = r["updated_at"]
                out.append(p)
            return out
        finally:
            conn.close()
    except Exception as e:
        print(f"Postgres CRM fetch notice: {e}")
        return []


def _norm_domain(dom: str, plat_id: int) -> str:
    d = (dom or "").lower().strip().replace("https://", "").replace("http://", "").replace("www.", "").split("/")[0]
    return d or f"id_{plat_id}"


def export_crm_snapshot(db_path: str) -> List[Dict[str, Any]]:
    """Extracts every platform row that has user-managed CRM, listing, qualification, or manual state."""
    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute("""
            SELECT id, name, domain, url, form_url, category, score, tier, high_level_category,
                   COALESCE(submission_mode, '') AS submission_mode,
                   COALESCE(is_core_target, 1) AS is_core_target,
                   COALESCE(is_registration_hub, 0) AS is_registration_hub,
                   status, submitted_url,
                   COALESCE(profile_status, '') AS profile_status,
                   COALESCE(profile_managed_by, '') AS profile_managed_by,
                   COALESCE(profile_url, '') AS profile_url,
                   COALESCE(profile_last_checked, '') AS profile_last_checked,
                   COALESCE(new_registration, 0) AS new_registration,
                   COALESCE(new_registration_count, 0) AS new_registration_count,
                   COALESCE(last_registration_at, '') AS last_registration_at,
                   COALESCE(crm_action_needed, 0) AS crm_action_needed,
                   COALESCE(crm_next_action, '') AS crm_next_action,
                   COALESCE(crm_notes, '') AS crm_notes,
                   COALESCE(primary_benefit, '') AS primary_benefit,
                   COALESCE(listing_method, '') AS listing_method,
                   COALESCE(qualification_status, '') AS qualification_status,
                   COALESCE(qualification_notes, '') AS qualification_notes,
                   COALESCE(reviewed_by, '') AS reviewed_by,
                   COALESCE(reviewed_at, '') AS reviewed_at
            FROM platforms
            WHERE COALESCE(profile_status, '') != ''
               OR COALESCE(profile_managed_by, '') != ''
               OR COALESCE(profile_url, '') != ''
               OR COALESCE(crm_next_action, '') != ''
               OR COALESCE(crm_notes, '') != ''
               OR COALESCE(new_registration, 0) = 1
               OR COALESCE(new_registration_count, 0) > 0
               OR COALESCE(crm_action_needed, 0) = 1
               OR COALESCE(submission_mode, '') = 'manual'
               OR COALESCE(reviewed_at, '') != ''
               OR COALESCE(qualification_notes, '') != ''
               OR status IN ('approved', 'submitted', 'not_suitable', 'dismissed')
        """).fetchall()
        records = []
        for r in rows:
            d = dict(r)
            d["domain_key"] = _norm_domain(d.get("domain", ""), d["id"])
            d["platform_id"] = d["id"]
            # CRITICAL: Keep empty string when untouched on baseline so baseline rows NEVER look newer than client edits
            d["updated_at"] = (d.get("reviewed_at") or d.get("profile_last_checked") or "").strip()
            records.append(d)
        return records
    finally:
        conn.close()


def persist_platform_crm_batch(platform_rows: List[Dict[str, Any]], db_path: str) -> None:
    """Flushes one or many platform CRM records in a single atomic JSON write and single Postgres transaction."""
    if not platform_rows:
        return
    prepared: List[tuple] = []
    snap_updates: Dict[str, Dict[str, Any]] = {}
    for platform_row in platform_rows:
        if not isinstance(platform_row, dict) or not platform_row.get("id"):
            continue
        pid = int(platform_row["id"])
        dom_key = _norm_domain(platform_row.get("domain", ""), pid)
        updated_at = (platform_row.get("reviewed_at") or platform_row.get("profile_last_checked") or _utc_now_str()).strip()
        payload = {f: platform_row.get(f) for f in (CRM_SYNC_FIELDS + CUSTOM_PLATFORM_FIELDS)}
        entry = dict(payload)
        entry["platform_id"] = pid
        entry["domain"] = platform_row.get("domain", "")
        entry["name"] = platform_row.get("name", "")
        entry["updated_at"] = updated_at
        snap_updates[dom_key] = entry
        prepared.append((dom_key, pid, str(platform_row.get("name") or ""), json.dumps(payload), updated_at))

    if not prepared:
        return

    snap_file = _snapshot_path(db_path)
    try:
        current: Dict[str, Any] = {}
        if os.path.exists(snap_file):
            with open(snap_file, "r", encoding="utf-8") as f:
                current = json.load(f) or {}
        if not isinstance(current, dict):
            current = {}
        current.update(snap_updates)
        tmp_path = snap_file + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=2)
        os.replace(tmp_path, snap_file)
    except Exception as e:
        print(f"Snapshot file batch save notice: {e}")

    _upsert_pg_batch(prepared)


def persist_platform_crm_record(platform_row: Dict[str, Any], db_path: str) -> None:
    """Flushes single platform CRM & custom-added state to local durable JSON snapshot & external PostgreSQL if set."""
    persist_platform_crm_batch([platform_row], db_path)


def reconcile_crm_overrides(overrides: List[Dict[str, Any]], db_path: str, *, also_persist_remote: bool = False) -> Dict[str, int]:
    """
    Merges saved CRM & qualification overrides into SQLite cleanly (field-level non-destructive merge:
    never blanks populated DB fields with empty values, and always fills any DB fields missing from baseline).
    """
    if not overrides:
        return {"restored": 0, "skipped": 0}

    conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    restored = 0
    skipped = 0
    dirty_rows: List[Dict[str, Any]] = []
    try:
        all_rows = conn.execute(
            """
            SELECT id, domain,
                   COALESCE(status, '') AS status,
                   COALESCE(submitted_url, '') AS submitted_url,
                   COALESCE(profile_status, '') AS profile_status,
                   COALESCE(profile_managed_by, '') AS profile_managed_by,
                   COALESCE(profile_url, '') AS profile_url,
                   COALESCE(profile_last_checked, '') AS profile_last_checked,
                   COALESCE(crm_next_action, '') AS crm_next_action,
                   COALESCE(crm_notes, '') AS crm_notes,
                   COALESCE(primary_benefit, '') AS primary_benefit,
                   COALESCE(listing_method, '') AS listing_method,
                   COALESCE(qualification_status, '') AS qualification_status,
                   COALESCE(qualification_notes, '') AS qualification_notes,
                   COALESCE(reviewed_by, '') AS reviewed_by,
                   COALESCE(reviewed_at, '') AS reviewed_at
            FROM platforms
            """
        ).fetchall()
        by_id = {int(r["id"]): dict(r) for r in all_rows}
        by_dom = {_norm_domain(r["domain"] or "", int(r["id"])): dict(r) for r in all_rows}

        for ov in overrides:
            if not isinstance(ov, dict):
                skipped += 1
                continue
            pid_raw = ov.get("platform_id") or ov.get("id")
            dom_raw = ov.get("domain_key") or ov.get("domain") or ""
            target = None
            if pid_raw is not None and str(pid_raw).isdigit() and int(pid_raw) in by_id:
                cand = by_id[int(pid_raw)]
                if not dom_raw or _norm_domain(cand.get("domain", ""), cand["id"]) == _norm_domain(dom_raw, int(pid_raw)):
                    target = cand
            if target is None and dom_raw:
                dk = _norm_domain(dom_raw, 0)
                if dk in by_dom:
                    target = by_dom[dk]
            if target is None:
                c_name = str(ov.get("name") or "").strip()
                c_dom = _norm_domain(str(ov.get("domain") or dom_raw or ""), 0)
                if c_name and c_dom and not c_dom.startswith("id_"):
                    try:
                        c_url = str(ov.get("url") or f"https://{c_dom}")
                        c_furl = str(ov.get("form_url") or c_url)
                        c_cat = str(ov.get("category") or "Global Venture & Accelerator Hubs")
                        c_hl = str(ov.get("high_level_category") or "Direct Startup Engagement & Intake")
                        c_score = int(ov.get("score") or 90)
                        c_tier = str(ov.get("tier") or "tier_1")
                        c_stat = str(ov.get("status") or "submitted")
                        c_ps = str(ov.get("profile_status") or ("Live" if c_stat == "submitted" else ""))
                        c_owner = str(ov.get("profile_managed_by") or "")
                        c_purl = str(ov.get("profile_url") or "")
                        c_plc = str(ov.get("profile_last_checked") or _utc_now_str())
                        c_nreg = 1 if bool(ov.get("new_registration")) else 0
                        c_ncnt = max(0, int(ov.get("new_registration_count") or 0))
                        c_act = 1 if bool(ov.get("crm_action_needed")) else 0
                        c_next = str(ov.get("crm_next_action") or "")
                        c_notes = str(ov.get("crm_notes") or "")
                        c_ben = str(ov.get("primary_benefit") or "Direct 1-to-1 Engagement")
                        c_lm = str(ov.get("listing_method") or "Direct programme submission")
                        c_qs = str(ov.get("qualification_status") or "Qualified")
                        c_qnotes = str(ov.get("qualification_notes") or "")
                        c_rby = str(ov.get("reviewed_by") or c_owner)
                        c_rat = str(ov.get("reviewed_at") or c_plc)
                        c_utm = f"https://eupnea.co.uk/?utm_source={c_dom.replace('.', '_')}&utm_medium=directory&utm_campaign=accelerator_2026"
                        cur = conn.execute(
                            """
                            INSERT INTO platforms (
                                name, category, url, domain, form_url, score, score_reasons, draft_pitch,
                                tracking_url, submitted_url, status, discovered_at, bot_verified, submission_mode, submitted_at,
                                category_type, tier, intake_type, is_core_target, high_level_category,
                                portal_link_ok, portal_http_status, form_link_ok, form_http_status,
                                is_registration_hub, profile_status, profile_managed_by, profile_url, profile_last_checked,
                                new_registration, new_registration_count, crm_action_needed, crm_next_action, crm_notes,
                                primary_benefit, listing_method, qualification_status, qualification_notes, reviewed_by, reviewed_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 'Restored manually added platform', 'Eupnea UK Accelerator listing', ?, ?, ?, CURRENT_TIMESTAMP, 1, 'manual', CURRENT_TIMESTAMP, 'submittable_directory', ?, 'direct_intake', 1, ?, 1, 200, 1, 200, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                c_name, c_cat, c_url, c_dom, c_furl, c_score, c_utm,
                                str(ov.get("submitted_url") or c_url), c_stat, c_tier, c_hl,
                                int(ov.get("is_registration_hub") or 0), c_ps, c_owner, c_purl, c_plc,
                                c_nreg, c_ncnt, c_act, c_next, c_notes, c_ben, c_lm,
                                c_qs, c_qnotes, c_rby, c_rat,
                            ),
                        )
                        new_row = dict(conn.execute("SELECT * FROM platforms WHERE id = ?", (cur.lastrowid,)).fetchone())
                        by_id[new_row["id"]] = new_row
                        by_dom[c_dom] = new_row
                        restored += 1
                        if also_persist_remote:
                            dirty_rows.append(new_row)
                        continue
                    except Exception as _ins_err:
                        print(f"Custom platform restore notice ({c_dom}): {_ins_err}")
                skipped += 1
                continue

            tid = int(target["id"])
            ov_ts = str(ov.get("updated_at") or ov.get("reviewed_at") or ov.get("profile_last_checked") or "").strip()
            cur_ts = str(target.get("reviewed_at") or target.get("profile_last_checked") or "").strip()
            ov_is_newer = bool(ov_ts and (not cur_ts or ov_ts >= cur_ts))

            set_cols = []
            set_vals: List[Any] = []
            for field in CRM_SYNC_FIELDS:
                if field not in ov or ov[field] is None:
                    continue
                val = ov[field]
                if field in ("new_registration", "crm_action_needed"):
                    val_int = 1 if bool(val) else 0
                    if ov_is_newer or (val_int == 1 and int(target.get(field) or 0) == 0):
                        set_cols.append(f"{field} = ?")
                        set_vals.append(val_int)
                elif field == "new_registration_count":
                    val_int = max(0, int(val or 0))
                    if ov_is_newer or val_int > int(target.get(field) or 0):
                        set_cols.append(f"{field} = ?")
                        set_vals.append(val_int)
                else:
                    val_str = str(val).strip()
                    cur_str = str(target.get(field) or "").strip()
                    if field in NON_DESTRUCTIVE_TEXT_FIELDS:
                        # Fill missing field OR overwrite only if incoming value is non-empty AND newer (or baseline empty)
                        if (val_str and not cur_str) or (val_str and ov_is_newer and val_str != cur_str):
                            set_cols.append(f"{field} = ?")
                            set_vals.append(val_str)
                    else:
                        if val_str and (not cur_str or (ov_is_newer and val_str != cur_str)):
                            set_cols.append(f"{field} = ?")
                            set_vals.append(val_str)

            if not set_cols:
                skipped += 1
                continue

            set_vals.append(tid)
            conn.execute(f"UPDATE platforms SET {', '.join(set_cols)} WHERE id = ?", set_vals)
            row_after = dict(conn.execute("SELECT * FROM platforms WHERE id = ?", (tid,)).fetchone())
            by_id[tid] = row_after
            restored += 1

            if also_persist_remote:
                dirty_rows.append(row_after)

        checkpoint_sqlite(conn)
        if also_persist_remote and dirty_rows:
            persist_platform_crm_batch(dirty_rows, db_path)
        return {"restored": restored, "skipped": skipped}
    finally:
        conn.close()


def init_and_restore_persistent_state(db_path: str) -> Dict[str, Any]:
    """Called at FastAPI startup to restore any Postgres / snapshot CRM overrides back into SQLite."""
    summary = {"postgres_restored": 0, "snapshot_restored": 0, "postgres_enabled": is_postgres_enabled()}
    snap_file = _snapshot_path(db_path)
    if os.path.exists(snap_file):
        try:
            with open(snap_file, "r", encoding="utf-8") as f:
                snap_map = json.load(f) or {}
            if isinstance(snap_map, dict) and snap_map:
                res_s = reconcile_crm_overrides(list(snap_map.values()), db_path, also_persist_remote=False)
                summary["snapshot_restored"] = res_s["restored"]
        except Exception as e:
            print(f"Snapshot startup restore notice: {e}")

    if is_postgres_enabled():
        pg_rows = _fetch_all_pg_overrides()
        if pg_rows:
            res_p = reconcile_crm_overrides(pg_rows, db_path, also_persist_remote=False)
            summary["postgres_restored"] = res_p["restored"]

    return summary
