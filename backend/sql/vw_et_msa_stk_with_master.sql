USE [Rep_Data]
GO

SET ANSI_NULLS ON
GO

SET QUOTED_IDENTIFIER ON
GO

/* VW_ET_MSA_STK_WITH_MASTER — v2 (2026-11-16): AVG_DENSITY removed, because VW_MASTER_PRODUCT v2 no
   longer has it. MSA reads this view; its output tables (ARS_MSA_TOTAL / GEN_ART / VAR_ART) keep their
   AVG_DENSITY column, left NULL (msa_result_storage maps by column name). Nothing else changed.
   Old: backup\VW_ET_MSA_STK_WITH_MASTER_before_2026-11-16.sql */
CREATE OR ALTER VIEW [dbo].[VW_ET_MSA_STK_WITH_MASTER]
AS
SELECT
    stk.DATE AS DATE,
    stk.WERKS AS ST_CD,
    stk.SLOC AS SLOC,
    stk.STK_Q AS STK_Q,
    mas.ARTICLE_NUMBER,
    mas.ARTICLE_DESC,
    mas.GEN_ART_NUMBER,
    mas.GEN_ART_DESC,
    mas.SEG,
    mas.DIV,
    mas.SUB_DIV,
    mas.MAJ_CAT,
    mas.CLR,
    mas.SZ,
    mas.MC_DESC,
    mas.MRP,
    mas.M_VND_CD,
    mas.M_VND_NM,
    mas.MACRO_MVGR,
    mas.MICRO_MVGR,
    mas.FAB,
    mas.SSN,
    mas.PAK_SZ,
    mas.RNG_SEG
FROM dbo.ET_MSA_STK AS stk
LEFT JOIN dbo.VW_MASTER_PRODUCT AS mas
    ON TRY_CAST(stk.MATNR AS BIGINT) = mas.ARTICLE_NUMBER;
GO
