"""
API v1 Router - Aggregates all endpoint routers
"""
from fastapi import APIRouter

# Phase 1: Auth, RBAC, RLS, Audit
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.users import router as users_router
from app.api.v1.endpoints.roles import router as roles_router
from app.api.v1.endpoints.rls import router as rls_router
from app.api.v1.endpoints.audit import router as audit_router

# Phase 2: Table Management, Upsert, Upload
from app.api.v1.endpoints.tables import router as tables_router
from app.api.v1.endpoints.data_ops import router as data_ops_router
from app.api.v1.endpoints.upload import router as upload_router

# Phase 4: MSA Stock Calculation
from app.api.v1.endpoints.msa_stock import router as msa_router
from app.api.v1.endpoints.msa import router as msa_legacy_router

# Phase 4c: BDC Creation
from app.api.v1.endpoints.bdc import router as bdc_router

# Phase 5: Settings
from app.api.v1.endpoints.settings import router as settings_router
from app.api.v1.endpoints.whatsapp_config import router as whatsapp_config_router

# Phase 6b: SLOC Validation / Data Validation
from app.api.v1.endpoints.sloc_validation import router as store_stock_router
from app.api.v1.endpoints.grid_builder import router as grid_builder_router
from app.api.v1.endpoints.merge_rules import router as merge_rules_router
from app.api.v1.endpoints.data_dictionary import router as data_dictionary_router

# Phase 7: Lookup Art Master
from app.api.v1.endpoints.lookup_art_master import router as lookup_art_master_router

# Data Checklist
from app.api.v1.endpoints.checklist import router as checklist_router

# Reports

# Report Generation hub — scheduled/manual/event-triggered report runs
from app.api.v1.endpoints.report_gen import router as report_gen_router

# Maintenance
from app.api.v1.endpoints.maintenance import router as maintenance_router

# Phase 6: Dashboard
from app.api.v1.endpoints.dashboard import router as dashboard_router

# Hold Dashboard — review HOLD_QTY across multiple angles
from app.api.v1.endpoints.hold_dashboard import router as hold_dashboard_router

# Pending Allocation — ARS_PEND_ALC lifecycle management
from app.api.v1.endpoints.pend_alc import router as pend_alc_router
# Pending Allocation › BDC Check (2026-11-30) — a BDC against SAP ZSTODO5 upload rules
from app.api.v1.endpoints.bdc_check import router as bdc_check_router

# GAP Report — multi-category algorithm-driven review surface
from app.api.v1.endpoints.gap_report import router as gap_report_router

# MSA vs Alloc review — per-grid national → store → option review of a batch
from app.api.v1.endpoints.msa_alloc_review import router as msa_alloc_review_router

api_router = APIRouter(prefix="/api/v1")

# Phase 1
api_router.include_router(auth_router)
api_router.include_router(users_router)
api_router.include_router(roles_router)
api_router.include_router(rls_router)
api_router.include_router(audit_router)

# Phase 2
api_router.include_router(tables_router)
api_router.include_router(data_ops_router)
api_router.include_router(upload_router)

# Phase 4: MSA Stock Calculation
api_router.include_router(msa_router)
api_router.include_router(msa_legacy_router)

# Phase 4c: BDC Creation
api_router.include_router(bdc_router)

# Phase 5
api_router.include_router(settings_router)
api_router.include_router(whatsapp_config_router)

# Phase 6b: Store Stock / Data Preparation
api_router.include_router(store_stock_router)
api_router.include_router(grid_builder_router)
api_router.include_router(merge_rules_router)
api_router.include_router(data_dictionary_router)

# Phase 7: Lookup Art Master
api_router.include_router(lookup_art_master_router)

# Phase 6
api_router.include_router(dashboard_router)
api_router.include_router(hold_dashboard_router)
api_router.include_router(bdc_check_router)      # before pend_alc: its own /pend-alc/bdc-check paths
api_router.include_router(pend_alc_router)
api_router.include_router(gap_report_router)
api_router.include_router(msa_alloc_review_router)

# Data Checklist
api_router.include_router(checklist_router)

# Reports

# Report Generation hub
api_router.include_router(report_gen_router)

# Listing
from app.api.v1.endpoints.listing import router as listing_router
from app.api.v1.endpoints.rdc_split_report import router as rdc_split_router
api_router.include_router(listing_router)
api_router.include_router(rdc_split_router)

# Maintenance (superadmin only)
api_router.include_router(maintenance_router)

# Pipeline (parallel MSA processing — replaces 20 machines)
from app.api.v1.endpoints.pipeline import router as pipeline_router
api_router.include_router(pipeline_router)

# Allocation Engine v2 (score-based, replaces Excel 8-level waterfall)
from app.api.v1.endpoints.allocation_engine import router as alloc_engine_router
api_router.include_router(alloc_engine_router)

# Daily Activity Log — audit_log rolled into review-ready daily pointers (superadmin)
from app.api.v1.endpoints.activity_log import router as activity_log_router
api_router.include_router(activity_log_router)

# Dev Sync Manager — one-way table refresh PROD (HOPC871) → DEV (superadmin)
from app.api.v1.endpoints.dev_sync import router as dev_sync_router
api_router.include_router(dev_sync_router)

# UPC Store Tracking — store-opening lifecycle tracker (dates/remarks history +
# live MBQ/stock/SLOC/fill-rate from ARS_GRID_MJ). Replaces the manual xlsx.
from app.api.v1.endpoints.upc_store_track import router as upc_store_track_router
api_router.include_router(upc_store_track_router)

# Reports › Grid Hierarchy — ARS_GRID_HIERARCHY columns, flags per MAJ_CAT,
# where each column is read / written, and data checks. Read-only.
from app.api.v1.endpoints.grid_hierarchy_report import router as grid_hierarchy_report_router
api_router.include_router(grid_hierarchy_report_router)

# Reports › Grid Stock Validation — RDC stock per grid value vs the CONT% plan and
# the stores' need (national / RDC), store and article drills. Read-only.
from app.api.v1.endpoints.grid_stock_validation import router as grid_stock_validation_router
api_router.include_router(grid_stock_validation_router)

# Reports › MSA Option Status — every option with MSA stock, company level: stock and
# sizes now, OPT_STATUS after the run, requirement / dispatched / left and why. Read-only.
from app.api.v1.endpoints.msa_option_status import router as msa_option_status_router
api_router.include_router(msa_option_status_router)
from app.api.v1.endpoints.slot_board import router as slot_board_router
api_router.include_router(slot_board_router)
# Article pictures from the article master bucket (MSA vs Alloc Review + MSA Option Status)
from app.api.v1.endpoints.article_images import router as article_images_router
api_router.include_router(article_images_router)
# Season (SSN) of articles for the SSN column of every report table (GhTable adds it)
from app.api.v1.endpoints.article_ssn import router as article_ssn_router
api_router.include_router(article_ssn_router)

# Reports › CONT% Plan — park, approve level by level, apply to Master_CONT_<grid>
from app.api.v1.endpoints.cont_plan import router as cont_plan_router
api_router.include_router(cont_plan_router)

# Settings › Approvals — approval sets, module mapping, requests of every module, the bell
from app.api.v1.endpoints.approvals import router as approvals_router
api_router.include_router(approvals_router)

# Reports › Size Swap — MSA sizes with stock and no size plan (Master_CONT_SZ),
# edited onto a plan size through Master_ALC_INPUT_SWAP_SZ, with history.
from app.api.v1.endpoints.swap_sz_report import router as swap_sz_report_router
api_router.include_router(swap_sz_report_router)

# Reports › ALC Report — the MR-ST-MJ ALC GAP REPORT workbook (ST-MJ, one-liner, CO-MJ, CO-ART,
# GEN-CLR, VAR-MSA, DIV-SUMMARY, DASHBOARD) live from the latest approved run; built once per run.
from app.api.v1.endpoints.alc_report import router as alc_report_router
api_router.include_router(alc_report_router)

# Table views on the server: each user's own view of a table and the admin defaults (Settings › Table defaults).
from app.api.v1.endpoints.ui_prefs import router as ui_prefs_router
api_router.include_router(ui_prefs_router)

# Master › Size A Articles — VAR_ARTs allocation treats as size 'A' (CONT 100 % of
# OPT_MBQ), kept in Master_ALC_INPUT_SZ_A_VAR_ART with history.
from app.api.v1.endpoints.sz_a_var_art import router as sz_a_var_art_router
api_router.include_router(sz_a_var_art_router)

# FA & CONS — Project-store & consumables data foundation: per-stream SLOC
# selection, dedicated MSA+store-stock calc, and the 3-col MBQ master.
from app.api.v1.endpoints.facons import router as facons_router
api_router.include_router(facons_router)

# GRT ALC — Bin-to-Bin Transfer: RDC bin stock → store pick list. Port of the
# GRT_ART_ALLOC Streamlit tool; owns the ARS_B2B_* tables (037_b2b_module.sql).
from app.api.v1.endpoints.b2b import router as b2b_router
api_router.include_router(b2b_router)

# 1SZ ALC — size allocation of broken-size RDC stock to stores short of those
# sizes. Port of the SZ1 Allocation Streamlit tool; owns the ARS_SZ1_* tables
# (039_sz1_module.sql). Spec: manual/sz1_alloc.md.
from app.api.v1.endpoints.sz1 import router as sz1_router
api_router.include_router(sz1_router)

# BIN2BIN ALC — whole-bin allocation: warehouse bins go whole to the store whose
# requirement they fit best (eligibility % against a threshold), with the store
# list, bin inventory (SAP LQUA) and requirement generated in ARS. Owns the
# ARS_BBA_* tables (042_bba_module.sql). Spec: docs/BIN2BIN_ALC_BLUEPRINT.md.
from app.api.v1.endpoints.bin2bin import router as bin2bin_router
api_router.include_router(bin2bin_router)

# Release Notes / Changelog — recorded changes auto-compiled into daily notes.
from app.api.v1.endpoints.release_notes import router as release_notes_router
api_router.include_router(release_notes_router)

from app.api.v1.endpoints.business_rules import router as business_rules_router
api_router.include_router(business_rules_router)

# Settings › History & Archive — per-table X runs kept in history / Y days in
# the archive, session register, run + change logs, Preview / Run now (superadmin)
from app.api.v1.endpoints.history_archive import router as history_archive_router
api_router.include_router(history_archive_router)

# SAP Integration — read-only, self-contained module that pulls data FROM SAP
# into local SAP_* staging tables (via the universal-MCP gateway) on a schedule.
from app.api.v1.endpoints.sap import router as sap_router
api_router.include_router(sap_router)

# Snowflake Configuration — the single app-wide Snowflake connection used by
# the SAP Snowflake door AND the Report Generation engine/scheduler.
from app.api.v1.endpoints.snowflake_config import router as snowflake_config_router
api_router.include_router(snowflake_config_router)

# Get Data — brings data INTO local SQL from outside sources on a schedule or on
# demand. Phase 1: Snowflake views → GD_SF_* tables, with AUTO/MANUAL run history.
from app.api.v1.endpoints.get_data import router as get_data_router
api_router.include_router(get_data_router)

# System Info — which branch / commit / code path / database this backend runs
# (paths and DB names for SUPER_ADMIN only). Feeds the sidebar branch badge.
from app.api.v1.endpoints.system_info import router as system_info_router
api_router.include_router(system_info_router)

# Background calls — GET /calls/{id} and /calls/{id}/result for any request sent
# with ?background=true (app/middleware/background_calls.py). Cloudflare ends a
# request to arsv3 after 100 s; long ones run behind and the page polls.
from app.api.v1.endpoints.calls import router as calls_router
api_router.include_router(calls_router)

# Settings › Server: the second process for loads, reports, SAP pulls and mails (2026-12-15)
from app.api.v1.endpoints.server_jobs import router as server_jobs_router
api_router.include_router(server_jobs_router)
