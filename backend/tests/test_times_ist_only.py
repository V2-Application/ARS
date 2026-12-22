"""
Times are IST — stored, sent, shown (user rule 2026-11-17; docs/obsidian/Time Standard (IST).md).

Fails when a backend file gets a NEW UTC clock: SYSUTCDATETIME / GETUTCDATE /
utcnow / timezone.utc / isoformat() + "Z". Use SYSDATETIME() in SQL (HOPC871's
clock is IST) and now_ist() from app/core/ist_time.py in Python.

ALLOWED = the lines each file still had on 17-Nov-2026 (main 39b3a2c), lowered as
each part was switched (step 1: Get Data, SAP pulls, connections). Lower a number (or drop the file) when its part is
switched to IST — never raise it.
"""
import os
import re

BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCAN = ("app", "scripts")
UTC_CLOCK = re.compile(r"SYSUTCDATETIME|GETUTCDATE|utcnow|timezone\.utc|isoformat\(\)\s*\+\s*[\"']Z[\"']")

# Stays UTC on purpose (not a time anyone reads, or needed to read old rows).
PERMANENT = {
    "app/security/jwt_handler.py": "login token expiry — the token standard counts in UTC; never stored",
    "app/core/ist_time.py": "the UTC → IST converters for rows written before the switch",
}

# Still UTC, to be switched phase by phase (Time Standard (IST).md, section 2). Only goes down.
ALLOWED = {
    "app/api/v1/endpoints/allocation_engine.py": 2,
    "app/api/v1/endpoints/auth.py": 2,
    "app/api/v1/endpoints/dashboard.py": 1,
    "app/api/v1/endpoints/hold_dashboard.py": 2,
    "app/api/v1/endpoints/listing.py": 1,
    "app/api/v1/endpoints/msa_stock.py": 1,
    "app/api/v1/endpoints/tables.py": 5,
    "app/audit/service.py": 1,
    "app/models/audit.py": 9,
    "app/models/rbac.py": 12,
    "app/models/retail.py": 13,
    "app/models/rls.py": 10,
    "app/models/table_mgmt.py": 3,
    "app/schemas/auth.py": 1,
    "app/services/allocation/engine.py": 7,
    "app/services/allocation_engine.py": 1,
    "app/services/audit_service.py": 2,
    "app/services/auth_service.py": 5,
    "app/services/background_duties.py": 2,
    "app/services/export_job_service.py": 4,
    "app/services/listing_job_manager.py": 4,
    "app/services/msa_job_service.py": 5,
    "app/services/msa_result_storage.py": 2,
    "app/services/parallel_pipeline.py": 5,
    "app/services/session_policy.py": 6,
    "app/services/snowflake_sync.py": 2,
    "app/services/tempdb_cleanup_service.py": 9,
    "app/services/upload_job_service.py": 8,
    "app/services/user_fields.py": 5,
    "scripts/001_create_schema.sql": 29,
    "scripts/010_data_change_log.sql": 1,
    "scripts/011_create_msa_result_tables.sql": 12,
    "scripts/012_create_msa_tracking_tables.sql": 3,
    "scripts/013_create_msa_storage_jobs.sql": 1,
    "scripts/015_add_category_rls.sql": 1,
    "scripts/017_report_generation.sql": 3,
    "scripts/020_allocation_engine_tables.sql": 4,
    "scripts/azure_claude_schema.sql": 28,
    "scripts/create_claude_db.sql": 27,
    "scripts/create_rep_data_db.sql": 17,
    "scripts/run_009_upload_jobs.py": 1,
    "scripts/run_010_data_change_log.py": 1,
}


def utc_lines():
    out = {}
    for top in SCAN:
        for root, _dirs, files in os.walk(os.path.join(BACKEND, top)):
            if "__pycache__" in root:
                continue
            for f in files:
                if not f.endswith((".py", ".sql")):
                    continue
                path = os.path.join(root, f)
                rel = os.path.relpath(path, BACKEND).replace(os.sep, "/")
                with open(path, encoding="utf-8", errors="ignore") as fh:
                    n = sum(1 for line in fh if UTC_CLOCK.search(line))
                if n:
                    out[rel] = n
    return out


def test_no_new_utc_clock():
    over = [(rel, n, ALLOWED.get(rel, 0)) for rel, n in sorted(utc_lines().items())
            if rel not in PERMANENT and n > ALLOWED.get(rel, 0)]
    assert not over, (
        "Times are stored in IST (docs/obsidian/Time Standard (IST).md): use SYSDATETIME() / now_ist(), "
        "not SYSUTCDATETIME / GETUTCDATE / utcnow / timezone.utc / + 'Z'. New UTC lines in: "
        + "; ".join(f"{rel} ({n} lines, allowed {a})" for rel, n, a in over))


def test_the_pattern_catches_every_utc_clock():
    for s in ("x = SYSUTCDATETIME()", "DEFAULT GETUTCDATE()", "datetime.utcnow()", "default=datetime.utcnow",
              "datetime.now(timezone.utc)", "return v.isoformat() + \"Z\""):
        assert UTC_CLOCK.search(s), s
    for s in ("SYSDATETIME()", "GETDATE()", "now_ist()", "ist_iso(v)", "v.isoformat()"):
        assert not UTC_CLOCK.search(s), s
