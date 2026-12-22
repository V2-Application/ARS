/* ============================================================================
   042_bba_module.sql
   BIN2BIN ALC — whole-bin allocation: warehouse bins go whole to the store
   whose open requirement they fit best (eligibility % against a threshold).
   Database: Rep_Data (Data DB).  Created: 2026-10-16.

   This file is the ONE source of the schema. app/services/bba_schema.py reads
   it and executes it batch by batch (split on GO) the first time the module is
   used, and again from BIN2BIN ALC → "Repair tables". Every statement is
   idempotent — safe to re-run at any time.

   Prefix ARS_BBA_*: ARS_B2B_* (GRT ALC), B2B_* (the GRT Streamlit tool),
   ARS_BIN_* (the July 2026 spec) and ARS_BIN_*_DHYANU are taken, and
   ARS_BIN2BIN_* would match any LIKE 'ARS_BIN_%' ('_' is a one-character
   wildcard). Spec: docs/BIN2BIN_ALC_BLUEPRINT.md, then the module dossier
   frontend/public/docs/manual/bin2bin_alc.md.

   Layout, each on purpose:
     * ONE build table for the four input steps (KIND = SCOPE | INV | REQ |
       PACK), as 1SZ ALC's ARS_SZ1_BUILD: one place for status, progress,
       checks and the source stamps that drive the freshness banners.
     * Builds never overwrite each other: every row carries its BUILD_ID, and a
       build's rows are written and checked in ONE transaction, so a failed or
       cancelled build leaves nothing behind and the previous build stays
       current. "Current" = the latest DONE build of its kind.
     * A pack (KIND = PACK) freezes one store list, one inventory and one
       requirement build; a session reads only a pack.
     * Sizes are SZ, as in the grid and 1SZ ALC; an article-less bin row
       (an uploaded Bin Master without articles) is stored with ART = ''.
   ============================================================================ */


/* ── 1. Settings ─────────────────────────────────────────────────────────── */
IF OBJECT_ID('dbo.ARS_BBA_SETTING', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_SETTING (
        SETTING_KEY     NVARCHAR(60)   NOT NULL CONSTRAINT PK_ARS_BBA_SETTING PRIMARY KEY,
        SETTING_VALUE   NVARCHAR(400)  NULL,
        UPDATED_BY      NVARCHAR(100)  NULL,
        UPDATED_AT      DATETIME2(0)   NOT NULL CONSTRAINT DF_ARS_BBA_SETTING_AT DEFAULT (SYSDATETIME())
    );
END
GO


/* ── 2. Input builds: store list, inventory, requirement, pack ───────────── */
IF OBJECT_ID('dbo.ARS_BBA_BUILD', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_BUILD (
        BUILD_ID        INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_ARS_BBA_BUILD PRIMARY KEY,
        KIND            NVARCHAR(10)   NOT NULL,      -- SCOPE | INV | REQ | PACK
        STATUS          NVARCHAR(12)   NOT NULL,      -- RUNNING | DONE | FAILED | CANCELLED
        SOURCE          NVARCHAR(30)   NULL,          -- MASTER · SAP_LQUA / GRT_BIN_MASTER · ARS_DEMAND
        SCOPE_ID        INT            NULL,          -- REQ, PACK: the store list it was built for
        INV_ID          INT            NULL,          -- REQ, PACK: the inventory it was built for
        REQ_ID          INT            NULL,          -- PACK
        PARAMS_JSON     NVARCHAR(MAX)  NULL,          -- every choice the build was given
        SRC_JSON        NVARCHAR(MAX)  NULL,          -- source stamps: LQUA pull time, grid change time, …
        CHECKS_JSON     NVARCHAR(MAX)  NULL,
        SUMMARY_JSON    NVARCHAR(MAX)  NULL,
        ROW_COUNT       INT            NULL,
        PROGRESS        NVARCHAR(300)  NULL,
        PROGRESS_PCT    INT            NULL,
        ERROR           NVARCHAR(MAX)  NULL,
        CREATED_BY      NVARCHAR(100)  NULL,
        STARTED_AT      DATETIME2(0)   NOT NULL CONSTRAINT DF_ARS_BBA_BUILD_AT DEFAULT (SYSDATETIME()),
        FINISHED_AT     DATETIME2(0)   NULL,
        SECONDS         DECIMAL(9,1)   NULL,
        CONSTRAINT CK_ARS_BBA_BUILD_KIND CHECK (KIND IN ('SCOPE', 'INV', 'REQ', 'PACK'))
    );
    CREATE INDEX IX_ARS_BBA_BUILD_KIND ON dbo.ARS_BBA_BUILD (KIND, STATUS, BUILD_ID DESC);
END
GO

/* 1A — the stores a cycle may serve; left-out stores are kept with a reason */
IF OBJECT_ID('dbo.ARS_BBA_SCOPE_STORE', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_SCOPE_STORE (
        BUILD_ID        INT            NOT NULL,
        ST_CD           NVARCHAR(20)   NOT NULL,
        ST_NM           NVARCHAR(100)  NULL,
        RDC             NVARCHAR(10)   NULL,
        HUB             NVARCHAR(10)   NULL,
        ST_STATUS       NVARCHAR(10)   NULL,          -- OLD | NEW | UPC (store master)
        OP_DT           DATE           NULL,
        ZONE            NVARCHAR(20)   NULL,
        REG             NVARCHAR(20)   NULL,
        STATE           NVARCHAR(50)   NULL,
        ST_TYP          NVARCHAR(20)   NULL,
        STORE_TAG       NVARCHAR(50)   NULL,          -- unused since 2026-10-17 (always NULL)
        STORE_SEQ       INT            NULL,          -- row number (RDC → HUB → code); NULL when left out.
                                                      -- Not a priority since 2026-10-17: demand decides.
        INCLUDED        BIT            NOT NULL,
        EXCLUDE_REASON  NVARCHAR(30)   NULL,
        CONSTRAINT PK_ARS_BBA_SCOPE_STORE PRIMARY KEY (BUILD_ID, ST_CD)
    );
END
GO

/* 2026-10-17 — the store's LISTING (1 = eligible for listing) */
IF COL_LENGTH('dbo.ARS_BBA_SCOPE_STORE', 'LISTING') IS NULL
    ALTER TABLE dbo.ARS_BBA_SCOPE_STORE ADD LISTING INT NULL;
GO

/* 1B — one row per bin, and its contents per article */
IF OBJECT_ID('dbo.ARS_BBA_BIN', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_BIN (
        BUILD_ID        INT            NOT NULL,
        BIN             NVARCHAR(60)   NOT NULL,      -- RDC-LGPLA, e.g. DH24-A2-0101-B1
        BIN_RDC         NVARCHAR(10)   NOT NULL,
        LGTYP           NVARCHAR(10)   NULL,          -- storage type: E01 (DH24), E03 (DW01)
        LPTYP           NVARCHAR(10)   NULL,          -- bin type (LAGP): G1 = processed GRT, F1 = fresh
        LGPLA           NVARCHAR(40)   NULL,
        ROWS_N          INT            NOT NULL,
        KEYS_MJ         INT            NOT NULL,      -- distinct MAJ_CAT
        KEYS_SZ         INT            NOT NULL,      -- distinct MAJ_CAT + SZ
        QTY             INT            NOT NULL,
        QTY_UNMAPPED    INT            NOT NULL,      -- units of articles missing from the product master
        TOP_MAJ_CAT     NVARCHAR(200)  NULL,
        INCLUDED        BIT            NOT NULL,
        EXCLUDE_REASON  NVARCHAR(30)   NULL,          -- LOCKED | IN_MOTION | GRT_PICKED | SMALL_BIN | BIG_BIN | PASTE_EXCLUDE | …
        CONSTRAINT PK_ARS_BBA_BIN PRIMARY KEY (BUILD_ID, BIN)
    );
END
GO

IF OBJECT_ID('dbo.ARS_BBA_BIN_STOCK', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_BIN_STOCK (
        BUILD_ID        INT            NOT NULL,
        BIN             NVARCHAR(60)   NOT NULL,
        ART             NVARCHAR(40)   NOT NULL,      -- '' when the source has no article
        GEN_ART_NUMBER  NVARCHAR(40)   NULL,
        CLR             NVARCHAR(60)   NULL,
        SEG             NVARCHAR(20)   NULL,
        DIV             NVARCHAR(50)   NULL,
        SUB_DIV         NVARCHAR(50)   NULL,
        MAJ_CAT         NVARCHAR(200)  NOT NULL,      -- '#UNMAPPED' when not in the product master
        SZ              NVARCHAR(50)   NOT NULL,
        SSN             NVARCHAR(20)   NULL,
        QTY             INT            NOT NULL,      -- per INV_QTY_BASIS (VERME by default)
        QTY_TOTAL       INT            NULL,          -- GESME
        MAPPED          BIT            NOT NULL,
        CONSTRAINT PK_ARS_BBA_BIN_STOCK PRIMARY KEY (BUILD_ID, BIN, ART)
    );
    CREATE INDEX IX_ARS_BBA_BIN_STOCK_CAT ON dbo.ARS_BBA_BIN_STOCK (BUILD_ID, MAJ_CAT, SZ);
END
GO

/* 1C — requirement per store × MAJ_CAT, and per store × MAJ_CAT × SZ */
IF OBJECT_ID('dbo.ARS_BBA_REQ_MJ', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_REQ_MJ (
        BUILD_ID        INT            NOT NULL,
        ST_CD           NVARCHAR(20)   NOT NULL,
        MAJ_CAT         NVARCHAR(200)  NOT NULL,
        RDC             NVARCHAR(10)   NULL,
        SEG             NVARCHAR(20)   NULL,
        DIV             NVARCHAR(50)   NULL,
        SUB_DIV         NVARCHAR(50)   NULL,
        SSN             NVARCHAR(20)   NULL,
        ACS_D           DECIMAL(18,2)  NULL,
        MJ_MBQ          DECIMAL(18,2)  NULL,
        MJ_STK          DECIMAL(18,2)  NULL,
        MJ_PEND         DECIMAL(18,2)  NULL,          -- information: STK already includes open pending
        REQ_MJ          INT            NOT NULL,
        CONSTRAINT PK_ARS_BBA_REQ_MJ PRIMARY KEY (BUILD_ID, ST_CD, MAJ_CAT)
    );
END
GO

IF OBJECT_ID('dbo.ARS_BBA_REQ_SZ', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_REQ_SZ (
        BUILD_ID        INT            NOT NULL,
        ST_CD           NVARCHAR(20)   NOT NULL,
        MAJ_CAT         NVARCHAR(200)  NOT NULL,
        SZ              NVARCHAR(50)   NOT NULL,
        RDC             NVARCHAR(10)   NULL,
        CONT_PCT_SZ     DECIMAL(9,4)   NULL,
        CONT_SRC        NVARCHAR(20)   NULL,
        MJ_SZ_MBQ       DECIMAL(18,2)  NULL,
        MJ_SZ_STK       DECIMAL(18,2)  NULL,
        REQ_SZ          INT            NOT NULL,
        CONSTRAINT PK_ARS_BBA_REQ_SZ PRIMARY KEY (BUILD_ID, ST_CD, MAJ_CAT, SZ)
    );
END
GO


/* ── 3. Sessions: one row per run, its aligned rows, unaligned bins, log ─── */
IF OBJECT_ID('dbo.ARS_BBA_SESSION', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_SESSION (
        SESSION_ID      INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_ARS_BBA_SESSION PRIMARY KEY,
        PACK_ID         INT            NOT NULL,
        STATUS          NVARCHAR(12)   NOT NULL,      -- RUNNING | PAUSED | PARKED | STOPPED | DONE | APPROVED | DISCARDED | CANCELLED | FAILED
        IS_DRY_RUN      BIT            NOT NULL CONSTRAINT DF_ARS_BBA_SESSION_DRY DEFAULT (0),
        IS_PARTIAL      BIT            NOT NULL CONSTRAINT DF_ARS_BBA_SESSION_PART DEFAULT (0),
        WAREHOUSE_RULE  NVARCHAR(12)   NOT NULL,      -- SAME | HOME_FIRST | ANY (no default — G11)
        SETTINGS_JSON   NVARCHAR(MAX)  NULL,
        PROGRESS        NVARCHAR(MAX)  NULL,          -- JSON: phase, threshold, pass, counters
        PROGRESS_PCT    INT            NULL,
        BINS_TOTAL      INT            NULL,
        BINS_ALIGNED    INT            NULL,
        QTY_TOTAL       INT            NULL,
        QTY_ALIGNED     INT            NULL,
        QTY_EXCESS      INT            NULL,
        EXCESS_PCT      DECIMAL(9,2)   NULL,
        REQ_TOTAL       INT            NULL,
        REQ_CONSUMED    INT            NULL,
        STORES_TOTAL    INT            NULL,
        STORES_SERVED   INT            NULL,
        CROSS_RDC_BINS  INT            NULL,
        CHECKS_JSON     NVARCHAR(MAX)  NULL,
        CHECKS_PASSED   BIT            NULL,
        SUMMARY_JSON    NVARCHAR(MAX)  NULL,          -- by pass, by reason, by RDC pair
        TIMINGS_JSON    NVARCHAR(MAX)  NULL,
        NOTE            NVARCHAR(400)  NULL,
        ERROR           NVARCHAR(MAX)  NULL,
        CREATED_BY      NVARCHAR(100)  NULL,
        CREATED_AT      DATETIME2(0)   NOT NULL CONSTRAINT DF_ARS_BBA_SESSION_AT DEFAULT (SYSDATETIME()),
        FINISHED_AT     DATETIME2(0)   NULL,
        APPROVED_BY     NVARCHAR(100)  NULL,
        APPROVED_AT     DATETIME2(0)   NULL,
        PEND_SESSION_ID NVARCHAR(20)   NULL,          -- 'BBA-<id>' once posted to Pend ALC
        EXCLUDED_BINS_JSON NVARCHAR(MAX) NULL         -- bins the approver left out ("approve without these bins")
    );
    CREATE INDEX IX_ARS_BBA_SESSION_STATUS ON dbo.ARS_BBA_SESSION (STATUS, CREATED_AT);
END
GO

/* phase 4 (approve) — a session table made by the phase 1–3 file lacks this column */
IF COL_LENGTH('dbo.ARS_BBA_SESSION', 'EXCLUDED_BINS_JSON') IS NULL
    ALTER TABLE dbo.ARS_BBA_SESSION ADD EXCLUDED_BINS_JSON NVARCHAR(MAX) NULL;
GO

IF OBJECT_ID('dbo.ARS_BBA_ALIGNED', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_ALIGNED (
        SESSION_ID      INT            NOT NULL,
        BIN             NVARCHAR(60)   NOT NULL,
        ART             NVARCHAR(40)   NOT NULL,
        ALIGN_SEQ       INT            NOT NULL,      -- order the bins were aligned in
        BIN_RDC         NVARCHAR(10)   NOT NULL,
        GEN_ART_NUMBER  NVARCHAR(40)   NULL,
        CLR             NVARCHAR(60)   NULL,
        SEG             NVARCHAR(20)   NULL,
        DIV             NVARCHAR(50)   NULL,
        SUB_DIV         NVARCHAR(50)   NULL,
        MAJ_CAT         NVARCHAR(200)  NOT NULL,
        SZ              NVARCHAR(50)   NOT NULL,
        SSN             NVARCHAR(20)   NULL,
        ALLOC_KEY       NVARCHAR(260)  NOT NULL,
        ST_CD           NVARCHAR(20)   NOT NULL,
        ST_NM           NVARCHAR(100)  NULL,
        ST_RDC          NVARCHAR(10)   NULL,
        STORE_SEQ       INT            NULL,
        CROSS_RDC       BIT            NOT NULL,
        QTY             INT            NOT NULL,      -- Aligned_Quantity: always the whole row
        BIN_QTY_AFTER_ALIGNMENT INT    NOT NULL CONSTRAINT DF_ARS_BBA_ALIGNED_AFTER DEFAULT (0),   -- 0: bins are never split
        REQ_ORIGINAL    INT            NOT NULL,      -- store × key REQ at the session start
        REV_REQ         INT            NOT NULL,      -- store × key remainder before this bin
        MIN_BIN_QTY_OR_REV_QTY INT     NOT NULL,
        REQ_CONSUMED    INT            NOT NULL,
        EXCESS          INT            NOT NULL,
        REQ_AFTER       INT            NOT NULL,
        TOTAL_QTY_BIN_WISE INT         NOT NULL,
        TOTAL_MIN_BIN_REV_QTY_BIN_WISE INT NOT NULL,
        CONT_PERCENT    DECIMAL(9,4)   NOT NULL,
        THRESHOLD_USED  DECIMAL(5,1)   NOT NULL,
        PHASE           NVARCHAR(10)   NOT NULL,      -- SIZE | MAJ_CAT
        PASS_NO         INT            NOT NULL,
        STRATEGY_USED   NVARCHAR(24)   NOT NULL,
        CONSTRAINT PK_ARS_BBA_ALIGNED PRIMARY KEY (SESSION_ID, BIN, ART)
    );
    CREATE INDEX IX_ARS_BBA_ALIGNED_STORE ON dbo.ARS_BBA_ALIGNED (SESSION_ID, ST_CD);
END
GO

IF OBJECT_ID('dbo.ARS_BBA_UNALIGNED', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_UNALIGNED (
        SESSION_ID      INT            NOT NULL,
        BIN             NVARCHAR(60)   NOT NULL,
        BIN_RDC         NVARCHAR(10)   NOT NULL,
        QTY             INT            NOT NULL,
        ROWS_N          INT            NOT NULL,
        KEYS_N          INT            NOT NULL,
        REASON          NVARCHAR(24)   NOT NULL,      -- NO_DEMAND_KEY | NO_STORE_FOR_RDC | REQ_TAKEN | BELOW_THRESHOLD | STORE_CAPS | STOPPED
        BEST_ST_CD      NVARCHAR(20)   NULL,          -- best store at the last pass
        BEST_CONT_PCT   DECIMAL(9,4)   NULL,
        CEILING_ST_CD   NVARCHAR(20)   NULL,          -- best store before any competition
        CEILING_CONT_PCT DECIMAL(9,4)  NULL,
        LAST_THRESHOLD  DECIMAL(5,1)   NULL,
        CONSTRAINT PK_ARS_BBA_UNALIGNED PRIMARY KEY (SESSION_ID, BIN)
    );
END
GO

IF OBJECT_ID('dbo.ARS_BBA_ELIG_LOG', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_ELIG_LOG (
        SESSION_ID      INT            NOT NULL,
        LOG_SEQ         INT            NOT NULL,
        PHASE           NVARCHAR(10)   NOT NULL,
        PASS_NO         INT            NOT NULL,
        THRESHOLD       DECIMAL(5,1)   NOT NULL,
        BIN             NVARCHAR(60)   NOT NULL,
        ST_CD           NVARCHAR(20)   NOT NULL,
        RANK_NO         INT            NOT NULL,
        POTENTIAL_QTY   INT            NOT NULL,
        TOTAL_BIN_QTY   INT            NOT NULL,
        CONT_PCT        DECIMAL(9,4)   NOT NULL,
        IS_ELIGIBLE     BIT            NOT NULL,
        IS_CHOSEN       BIT            NOT NULL,
        CONSTRAINT PK_ARS_BBA_ELIG_LOG PRIMARY KEY (SESSION_ID, LOG_SEQ)
    );
    CREATE INDEX IX_ARS_BBA_ELIG_LOG_BIN ON dbo.ARS_BBA_ELIG_LOG (SESSION_ID, BIN);
END
GO


/* ── 4. Bin locks: a bin approved to a store never enters a new inventory ── */
IF OBJECT_ID('dbo.ARS_BBA_BIN_LOCK', 'U') IS NULL
BEGIN
    CREATE TABLE dbo.ARS_BBA_BIN_LOCK (
        LOCK_ID         INT IDENTITY(1,1) NOT NULL CONSTRAINT PK_ARS_BBA_BIN_LOCK PRIMARY KEY,
        BIN             NVARCHAR(60)   NOT NULL,
        BIN_RDC         NVARCHAR(10)   NOT NULL,
        SESSION_ID      INT            NOT NULL,
        ST_CD           NVARCHAR(20)   NOT NULL,
        QTY_AT_LOCK     INT            NOT NULL,
        STATUS          NVARCHAR(12)   NOT NULL,      -- ACTIVE | RELEASED | DISPATCHED
        LOCKED_BY       NVARCHAR(100)  NULL,
        LOCKED_AT       DATETIME2(0)   NOT NULL CONSTRAINT DF_ARS_BBA_BIN_LOCK_AT DEFAULT (SYSDATETIME()),
        RELEASED_BY     NVARCHAR(100)  NULL,
        RELEASED_AT     DATETIME2(0)   NULL,
        RELEASE_REASON  NVARCHAR(200)  NULL
    );
    -- one ACTIVE lock per bin: a double lock is impossible, not merely checked
    CREATE UNIQUE INDEX UX_ARS_BBA_BIN_LOCK_ACTIVE ON dbo.ARS_BBA_BIN_LOCK (BIN) WHERE STATUS = 'ACTIVE';
END
GO

/* revert and the Approve page read a session's locks */
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE name = 'IX_ARS_BBA_BIN_LOCK_SESSION'
                                           AND object_id = OBJECT_ID('dbo.ARS_BBA_BIN_LOCK'))
    CREATE INDEX IX_ARS_BBA_BIN_LOCK_SESSION ON dbo.ARS_BBA_BIN_LOCK (SESSION_ID, STATUS);
GO
