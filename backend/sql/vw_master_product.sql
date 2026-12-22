USE [Rep_Data]
GO

SET ANSI_NULLS ON
GO

SET QUOTED_IDENTIFIER ON
GO

/* VW_MASTER_PRODUCT — v2 (2026-11-16, types 2026-11-17) for MASTER_PRODUCT loaded by Get Data job 40 from Snowflake
   V2RETAIL.ARS_GETDATA.V_GD_MASTER_PRODUCT (38 columns typed as the old table; FIT / BODY come in the table).
   Every kept column has the same name and type as before; only ART_TYPE is VARCHAR(4) (was 1).

   Removed (see exports\MASTER_PRODUCT_columns_ARS_usage_2026-11-16.xlsx):
     PRODUCT_ID, ERSDA, CREATE_DATE, MODIFY_DATE, FAB_OLD, IS_GENERIC, IS_PLANNING_USE, IS_ACTIVE,
     MATNR (BDC now takes the article number), AVG_DENSITY (VW_ET_MSA_STK_WITH_MASTER v2 drops it too)
   FIT, BODY now straight from the table (no longer the broader menu M_FIT / M_PATTERN).
   Still worked out here (local masters): MAJ_CAT swap, SZ swap, RNG_SEG, MERGE_RNG_SEG, C_ART, SZ_APPLICABLE.
   Blank / NULL cleaning ('NA', 0, 'A') unchanged.
   Apply only after the first run of job 40 (needs the new table). Old: backup\VW_MASTER_PRODUCT_before_2026-11-13.sql */
CREATE OR ALTER VIEW [dbo].[VW_MASTER_PRODUCT]
AS
SELECT
    /* ── IDENTIFIERS ──────────────────────────────────────────────────────── */
    ISNULL(MAS.ARTICLE_NUMBER,                                    0)         AS ARTICLE_NUMBER,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.ARTICLE_DESC)),                ''), 'NA')  AS ARTICLE_DESC,
    ISNULL(MAS.GEN_ART_NUMBER,                                    0)         AS GEN_ART_NUMBER,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.GEN_ART_DESC)),                ''), 'NA')  AS GEN_ART_DESC,

    /* ── SEGMENTATION ─────────────────────────────────────────────────────── */
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.SEG)),                         ''), 'NA')  AS SEG,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.DIV)),                         ''), 'NA')  AS DIV,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.SUB_DIV)),                     ''), 'NA')  AS SUB_DIV,
    -- Swapped: MAJ_CAT_FR in Master_ALC_INPUT_SWAP_MAJ_CAT → MAJ_CAT_TO, else original
    ISNULL(NULLIF(LTRIM(RTRIM(MC.MAJ_CAT)),                      ''), 'NA')  AS MAJ_CAT,
    ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(MAS.CLR)),                  ''), 'NA'), 'A')  AS CLR,
    -- Swapped: (MAJ_CAT, SZ) found as (MAJ_CAT, SIZE_INV) in Master_ALC_INPUT_SWAP_SZ → SIZE_PLN
    ISNULL(NULLIF(NULLIF(LTRIM(RTRIM(COALESCE(SZW.SIZE_PLN, MAS.SZ))), ''), 'NA'), 'A')  AS SZ,

    /* ── MERCH CATEGORY ───────────────────────────────────────────────────── */
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.MC_CODE)),                     ''), 'NA')  AS MC_CODE,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.MC_DESC)),                     ''), 'NA')  AS MC_DESC,

    /* ── PRICING & TYPE ───────────────────────────────────────────────────── */
    -- numeric(9,2) as before (the table holds DECIMAL(9,2); Snowflake already turns an MRP of 1 crore+ into NULL → 0)
    ISNULL(CAST(MAS.MRP AS NUMERIC(9,2)),                         0)         AS MRP,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.REG_SEG)),                     ''), 'NA')  AS REG_SEG,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.ART_TYPE)),                    ''), 'NA')  AS ART_TYPE,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.ATT_TYP)),                     ''), 'NA')  AS ATT_TYP,

    /* ── DATES ────────────────────────────────────────────────────────────── */
    ISNULL(CONVERT(VARCHAR(10), MAS.F_GRC_DATE,  120),           '0')       AS F_GRC_DATE,
    ISNULL(CONVERT(VARCHAR(10), MAS.L_GRC_DATE,  120),           '0')       AS L_GRC_DATE,

    /* ── VENDOR ───────────────────────────────────────────────────────────── */
    ISNULL(MAS.VENDOR_CODE,                                       0)         AS VENDOR_CODE,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.VENDOR_NAME)),                 ''), 'NA')  AS VENDOR_NAME,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.VENDOR_CITY)),                 ''), 'NA')  AS VENDOR_CITY,
    ISNULL(MAS.M_VND_CD,                                          0)         AS M_VND_CD,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.M_VND_NM)),                   ''), 'NA')  AS M_VND_NM,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.MERGE_VENDOR_CITY)),           ''), 'NA')  AS MERGE_VENDOR_CITY,

    /* ── VENDOR GROUPING ──────────────────────────────────────────────────── */
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.MACRO_MVGR)),                  ''), 'NA')  AS MACRO_MVGR,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.MICRO_MVGR)),                  ''), 'NA')  AS MICRO_MVGR,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.M_BUYING_TYPE)),               ''), 'NA')  AS M_BUYING_TYPE,

    /* ── FABRIC / WEAVE / YARN ────────────────────────────────────────────── */
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.FAB)),                         ''), 'NA')  AS FAB,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.WEAVE_1)),                     ''), 'NA')  AS WEAVE_1,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.WEAVE_2)),                     ''), 'NA')  AS WEAVE_2,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.WEAVE_3)),                     ''), 'NA')  AS WEAVE_3,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.M_YARN)),                      ''), 'NA')  AS M_YARN,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.M_YARN_02)),                   ''), 'NA')  AS M_YARN_02,

    /* ── MISC ─────────────────────────────────────────────────────────────── */
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.SSN)),                         ''), 'NA')  AS SSN,
    ISNULL(CAST(MAS.PAK_SZ AS NUMERIC(9,2)),                      0)         AS PAK_SZ,

    /* ── JOINED COLUMNS (local masters) ───────────────────────────────────── */
    ISNULL(NULLIF(LTRIM(RTRIM(COALESCE(RRS.RNG_SEG, MAS.REG_SEG))), ''), 'NA')  AS RNG_SEG,
    CASE WHEN C_ART.ARTICLE_CD IS NOT NULL THEN 'C_ART' ELSE 'NORMAL' END    AS C_ART,
    CASE
        WHEN SZ.MAJ_CAT IS NOT NULL AND SZ.SZ_APPLICABLE IS NOT NULL
         AND LTRIM(RTRIM(SZ.SZ_APPLICABLE)) <> ''
        THEN SZ.SZ_APPLICABLE
        ELSE 'N'
    END                                                                      AS SZ_APPLICABLE,
    CASE
        WHEN ISNULL(NULLIF(LTRIM(RTRIM(COALESCE(RRS.RNG_SEG, MAS.REG_SEG))), ''), 'NA') IN ('E','V')  THEN 'EV'
        WHEN ISNULL(NULLIF(LTRIM(RTRIM(COALESCE(RRS.RNG_SEG, MAS.REG_SEG))), ''), 'NA') IN ('P','SP') THEN 'PSP'
        ELSE 'NA'  -- safety: don't drop rows if a new tier appears
    END                                                                      AS MERGE_RNG_SEG,

    /* ── FROM THE TABLE (Snowflake M_FIT / M_BODY_STYLE) ──────────────────── */
    MAS.FIT                                                                  AS FIT,
    MAS.BODY                                                                 AS BODY,
    ISNULL(NULLIF(LTRIM(RTRIM(MAS.REF_ART)),                     ''), 'NA')  AS REF_ART

FROM       MASTER_PRODUCT           AS MAS   WITH (NOLOCK)
/* ── MAJ_CAT SWAP ───────────────────────────────────────────────────────── */
LEFT JOIN (
    SELECT CAST(LTRIM(RTRIM(SW.MAJ_CAT_FR))      AS VARCHAR(100)) AS MAJ_CAT_FR,
           CAST(MIN(LTRIM(RTRIM(SW.MAJ_CAT_TO))) AS VARCHAR(100)) AS MAJ_CAT_TO
    FROM   Master_ALC_INPUT_SWAP_MAJ_CAT AS SW WITH (NOLOCK)
    WHERE  NULLIF(LTRIM(RTRIM(SW.MAJ_CAT_TO)), '') IS NOT NULL
    GROUP BY LTRIM(RTRIM(SW.MAJ_CAT_FR))
)                                   AS SWP                 ON  MAS.MAJ_CAT       = SWP.MAJ_CAT_FR
CROSS APPLY (SELECT COALESCE(SWP.MAJ_CAT_TO, MAS.MAJ_CAT) AS MAJ_CAT) AS MC
/* ── SIZE SWAP ──────────────────────────────────────────────────────────── */
LEFT JOIN (
    SELECT CAST(LTRIM(RTRIM(SS.MAJ_CAT))       AS VARCHAR(100)) AS MAJ_CAT,
           CAST(LTRIM(RTRIM(SS.SIZE_INV))      AS VARCHAR(50))  AS SIZE_INV,
           CAST(MIN(LTRIM(RTRIM(SS.SIZE_PLN))) AS VARCHAR(50))  AS SIZE_PLN
    FROM   Master_ALC_INPUT_SWAP_SZ AS SS WITH (NOLOCK)
    WHERE  NULLIF(LTRIM(RTRIM(SS.SIZE_PLN)), '') IS NOT NULL
    GROUP BY LTRIM(RTRIM(SS.MAJ_CAT)), LTRIM(RTRIM(SS.SIZE_INV))
)                                   AS SZW                 ON  SZW.MAJ_CAT       = MC.MAJ_CAT
                                                           AND SZW.SIZE_INV      = LTRIM(RTRIM(MAS.SZ))
LEFT JOIN  MASTER_REV_RNG_SEG       AS RRS   WITH (NOLOCK) ON  MC.MAJ_CAT        = RRS.MAJ_CAT
                                                           AND TRY_CAST(MAS.MRP AS DECIMAL(18,2)) = TRY_CAST(RRS.MRP AS DECIMAL(18,2))
LEFT JOIN  ET_C_ARTICLE_DATA        AS C_ART WITH (NOLOCK) ON  MAS.ARTICLE_NUMBER = C_ART.ARTICLE_CD
LEFT JOIN  ARS_GRID_HIERARCHY       AS SZ    WITH (NOLOCK) ON  MC.MAJ_CAT        = SZ.MAJ_CAT
;
GO

/* ── VERIFY after applying (straight after the first run of Get Data job 40) ─
-- 1. One row per article (no fan-out):
SELECT (SELECT COUNT(*) FROM MASTER_PRODUCT) AS base_rows, (SELECT COUNT(*) FROM VW_MASTER_PRODUCT) AS view_rows;

-- 2. No MAJ_CAT_FR value survives (identity rows FR = TO excluded):
SELECT V.MAJ_CAT, COUNT(*) AS n FROM VW_MASTER_PRODUCT V
JOIN   Master_ALC_INPUT_SWAP_MAJ_CAT S ON S.MAJ_CAT_FR = V.MAJ_CAT AND S.MAJ_CAT_FR <> S.MAJ_CAT_TO
GROUP BY V.MAJ_CAT;

-- 3. Types as before (MAJ_CAT varchar(100), CLR varchar(35), SZ varchar(50), MRP / PAK_SZ numeric(9,2), ART_TYPE varchar(4)):
SELECT c.name, t.name, c.max_length, c.precision, c.scale FROM sys.columns c JOIN sys.types t ON c.user_type_id = t.user_type_id
WHERE  c.object_id = OBJECT_ID('dbo.VW_MASTER_PRODUCT') ORDER BY c.column_id;

-- 4. No (MAJ_CAT, SIZE_INV) pair survives, and no 'NA' CLR / SZ:
SELECT COUNT(*) FROM VW_MASTER_PRODUCT V JOIN Master_ALC_INPUT_SWAP_SZ S ON S.MAJ_CAT = V.MAJ_CAT AND S.SIZE_INV = V.SZ;
SELECT SUM(CASE WHEN CLR = 'NA' THEN 1 ELSE 0 END), SUM(CASE WHEN SZ = 'NA' THEN 1 ELSE 0 END) FROM VW_MASTER_PRODUCT;

-- Then run backend/sql/vw_et_msa_stk_with_master.sql (it is built on this view).
*/
