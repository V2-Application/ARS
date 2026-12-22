USE [Rep_Data]
GO

/****** Object:  View [dbo].[VW_MASTER_STORE]    Script Date: 17-10-2026 ******/
SET ANSI_NULLS ON
GO

SET QUOTED_IDENTIFIER ON
GO

/* ── VW_MASTER_STORE — the listed-store master, for every module ──────────────
   One row per row of Master_ALC_INPUT_ST_MASTER with LISTING = 1 (unlisted
   stores never appear), enriched from the Snowflake store plant master
   (GD_SF_STORE_PLANT_MASTER, loaded by Get Data). Read-only, no module prefix:
   any module may read it. The store master is not de-duplicated here — a code
   that appears twice there appears twice here (fix the master).

   Clean-up rules (same style as VW_MASTER_PRODUCT):
     codes      ST_CD / RDC / HUB          trimmed, upper case; blank → NULL
     names      ST_NM / ST_FULL_NM         trimmed; blank → 'NA'
     dims       ZONE … OLD_NEW             trimmed, upper case; blank / '#N/A' → 'NA'
                                           ('NA' also when the store has no plant row — see HAS_PLANT)
     dates      PLANT_OP_DT / ST_CL_DT     real dates, or text ('15-Jan-23', '1/24/2026');
                                           'NA' / '0.00' / blank → NULL; before 1901 (Excel's
                                           zero date 30-12-1899) → NULL, so it never closes a store
     numbers    ST_AREA … EXCESS_DAYS      numbers or text; not a number → NULL
   The plant master is joined on ST_CD; if Get Data ever loads a code twice, the
   ACT row wins, then the latest opening date, so the view never fans out.

   Plant master columns read here (and ONLY these — they are in both the old
   ARS_BRONZE.STORE_PLANT_MASTER layout and the AKS_SILVER.SLV_MIS_STORE_MASTER
   layout the Snowflake view V_GD_STORE_PLANT_MASTER reads since 19-Nov-2026):
     ST_CD ST_FULL_NM ZONE REG AREA STATE ST_PART ST_TYP ST_STAT OLD_NEW
     ST_OP_DT ST_CL_DT ST_AREA ST_FIX AVG_PSF EXCESS_DAYS _GD_LOADED_AT
   Do not add a plant column the Snowflake source may drop: a view that names a
   missing column fails for EVERY reader (20-Nov-2026: ID and FEST_STATUS went →
   'binding errors', store scope down on every page). Get Data now refuses a
   load that would drop a column a view uses (get_data_sync_service._view_guard).

   FEST_STATUS (DH24 / DW01 festival RDC) is not in the MIS store master; kept as
   'NA' so queries that select it still run. No ARS code reads it.

   IS_ACTIVE = 0 when the plant master says the store is IN-ACT, or OLD_NEW is
   CLOSED, or its close date has been reached; else 1 (a store with no plant row
   counts as active).

   Created by hand from this file, or by BIN2BIN ALC (Repair tables / first use)
   when the view is missing. Change it here, then run this file.
*/
CREATE OR ALTER VIEW [dbo].[VW_MASTER_STORE]
AS
SELECT
    /* ── IDENTITY ─────────────────────────────────────────────────────────── */
    -- nvarchar | store = SAP plant code
    UPPER(NULLIF(LTRIM(RTRIM(SM.ST_CD)),                         ''))        AS ST_CD,
    ISNULL(NULLIF(LTRIM(RTRIM(SM.ST_NM)),                        ''), 'NA')  AS ST_NM,
    ISNULL(NULLIF(LTRIM(RTRIM(PM.ST_FULL_NM)),                   ''), 'NA')  AS ST_FULL_NM,

    /* ── SUPPLY ───────────────────────────────────────────────────────────── */
    -- warehouse that serves the store, and its hub (store master)
    UPPER(NULLIF(LTRIM(RTRIM(SM.RDC)),                           ''))        AS RDC,
    UPPER(NULLIF(LTRIM(RTRIM(SM.HUB)),                           ''))        AS HUB,
    -- festival RDC (DH24 / DW01): not in the MIS store master since 19-Nov-2026 → always 'NA'
    CAST('NA' AS varchar(10))                                                AS FEST_STATUS,

    /* ── LOCATION (plant master) ──────────────────────────────────────────── */
    X.ZONE,
    X.REG,
    X.AREA,
    X.STATE,
    X.ST_PART,

    /* ── TYPE & STATUS ────────────────────────────────────────────────────── */
    -- store master: OLD / UPC
    UPPER(ISNULL(NULLIF(LTRIM(RTRIM(SM.ST_STATUS)),              ''), 'NA')) AS ST_STATUS,
    -- plant master: STORE / HUB / DC …, ACT / UPC / IN-ACT …, OLD / NEW / UPC / CLOSED
    X.ST_TYP,
    X.ST_STAT,
    X.OLD_NEW,
    CASE WHEN X.ST_STAT = 'IN-ACT' OR X.OLD_NEW = 'CLOSED'
              OR X.ST_CL_DT <= CAST(GETDATE() AS date) THEN 0 ELSE 1 END  AS IS_ACTIVE,
    -- always 1 here
    SM.LISTING,

    /* ── DATES ────────────────────────────────────────────────────────────── */
    -- store master opening date (date)
    SM.OP_DT,
    -- plant master opening / closing date, parsed
    X.PLANT_OP_DT,
    X.ST_CL_DT,

    /* ── REPLENISHMENT (store master) ─────────────────────────────────────── */
    SM.MANUAL_ST_PRIORITY,
    SM.SL_CVR,
    SM.INT_DAYS,
    SM.PRD_DAYS,

    /* ── SIZE (plant master) ──────────────────────────────────────────────── */
    TRY_CONVERT(decimal(12, 2), PM.ST_AREA)                                  AS ST_AREA,
    TRY_CONVERT(decimal(12, 3), PM.ST_FIX)                                   AS ST_FIX,
    TRY_CONVERT(decimal(12, 2), PM.AVG_PSF)                                  AS AVG_PSF,
    TRY_CONVERT(int, TRY_CONVERT(decimal(12, 2), PM.EXCESS_DAYS))            AS EXCESS_DAYS,

    /* ── LINEAGE ──────────────────────────────────────────────────────────── */
    CASE WHEN PM.ST_CD_KEY IS NULL THEN 0 ELSE 1 END                         AS HAS_PLANT,
    PM._GD_LOADED_AT                                                         AS PLANT_LOADED_AT

FROM       dbo.Master_ALC_INPUT_ST_MASTER AS SM WITH (NOLOCK)
LEFT JOIN (
            SELECT P.ST_FULL_NM, P.ZONE, P.REG, P.AREA, P.STATE, P.ST_PART, P.ST_TYP,
                   P.ST_STAT, P.OLD_NEW, P.ST_OP_DT, P.ST_CL_DT, P.ST_AREA, P.ST_FIX, P.AVG_PSF,
                   P.EXCESS_DAYS, P._GD_LOADED_AT,
                   UPPER(LTRIM(RTRIM(P.ST_CD))) COLLATE DATABASE_DEFAULT AS ST_CD_KEY,
                   ROW_NUMBER() OVER (PARTITION BY UPPER(LTRIM(RTRIM(P.ST_CD)))
                                      ORDER BY CASE WHEN UPPER(LTRIM(RTRIM(P.ST_STAT))) = 'ACT' THEN 0 ELSE 1 END,
                                               P.ST_OP_DT DESC, P.ST_FULL_NM) AS RN
              FROM dbo.GD_SF_STORE_PLANT_MASTER AS P WITH (NOLOCK)
          ) AS PM
       ON  PM.RN = 1
      AND  PM.ST_CD_KEY = UPPER(LTRIM(RTRIM(SM.ST_CD))) COLLATE DATABASE_DEFAULT
CROSS APPLY (
            SELECT
                -- a real date, or text: '15-Jan-23' (dd mon yy) · '15-Jan-2023' · '1/24/2026' (US m/d/yyyy) · '2023-01-15'
                COALESCE(TRY_CONVERT(date, REPLACE(LTRIM(RTRIM(PM.ST_OP_DT)), '-', ' '), 6),
                         TRY_CONVERT(date, REPLACE(LTRIM(RTRIM(PM.ST_OP_DT)), '-', ' '), 106),
                         TRY_CONVERT(date, LTRIM(RTRIM(PM.ST_OP_DT)), 101),
                         TRY_CONVERT(date, LTRIM(RTRIM(PM.ST_OP_DT)), 23))                    AS OP_DT_RAW,
                COALESCE(TRY_CONVERT(date, REPLACE(LTRIM(RTRIM(PM.ST_CL_DT)), '-', ' '), 6),
                         TRY_CONVERT(date, REPLACE(LTRIM(RTRIM(PM.ST_CL_DT)), '-', ' '), 106),
                         TRY_CONVERT(date, LTRIM(RTRIM(PM.ST_CL_DT)), 101),
                         TRY_CONVERT(date, LTRIM(RTRIM(PM.ST_CL_DT)), 23))                    AS CL_DT_RAW
          ) AS D
CROSS APPLY (
            SELECT
                UPPER(ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(PM.ZONE)),        ''), '#N/A'), 'NA')) AS ZONE,
                UPPER(ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(PM.REG)),         ''), '#N/A'), 'NA')) AS REG,
                UPPER(ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(PM.AREA)),        ''), '#N/A'), 'NA')) AS AREA,
                UPPER(ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(PM.STATE)),       ''), '#N/A'), 'NA')) AS STATE,
                UPPER(ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(PM.ST_PART)),     ''), '#N/A'), 'NA')) AS ST_PART,
                UPPER(ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(PM.ST_TYP)),      ''), '#N/A'), 'NA')) AS ST_TYP,
                UPPER(ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(PM.ST_STAT)),     ''), '#N/A'), 'NA')) AS ST_STAT,
                UPPER(ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(PM.OLD_NEW)),     ''), '#N/A'), 'NA')) AS OLD_NEW,
                -- before 1901 = Excel's zero date (30-12-1899) = no date
                CASE WHEN D.OP_DT_RAW >= '19010101' THEN D.OP_DT_RAW END                     AS PLANT_OP_DT,
                CASE WHEN D.CL_DT_RAW >= '19010101' THEN D.CL_DT_RAW END                     AS ST_CL_DT
          ) AS X
WHERE      SM.LISTING = 1

;
GO

/* ── VERIFY after deploy ─────────────────────────────────────────────────────
-- 1. Exactly the listed stores, no fan-out from the plant master:
SELECT (SELECT COUNT(*) FROM Master_ALC_INPUT_ST_MASTER WHERE LISTING = 1) AS listed_rows,
       (SELECT COUNT(*) FROM VW_MASTER_STORE)                              AS view_rows;

-- 2. Listed stores with no plant-master row (zone / status unknown):
SELECT ST_CD, ST_NM, RDC FROM VW_MASTER_STORE WHERE HAS_PLANT = 0 ORDER BY ST_CD;

-- 3. Plant dates that did not parse (should only be 'NA' / '0.00' / blank):
SELECT P.ST_CL_DT, COUNT(*) FROM GD_SF_STORE_PLANT_MASTER P
JOIN   VW_MASTER_STORE V ON V.ST_CD = UPPER(LTRIM(RTRIM(P.ST_CD)))
WHERE  V.ST_CL_DT IS NULL GROUP BY P.ST_CL_DT;

-- 4. Listed stores the plant master calls closed / inactive:
SELECT ST_CD, ST_NM, ST_STAT, OLD_NEW, ST_CL_DT FROM VW_MASTER_STORE WHERE IS_ACTIVE = 0;
*/
