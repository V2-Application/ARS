/* V2RETAIL.ARS_GETDATA.V_GD_MASTER_PRODUCT — Snowflake source of ARS MASTER_PRODUCT (Get Data job 40, full replace,
   key ARTICLE_NUMBER, no table prefix). Saved through ARS Get Data › Views (name MASTER_PRODUCT → V_GD_MASTER_PRODUCT).

   Reads SILVER.VW_PRODUCT_MASTER only — no join (user, 2026-11-16).
   Every column is cast to the type of the old DataV2 MASTER_PRODUCT so Get Data creates the same types (2026-11-17):
     text → plain ASCII (non-breaking space → space, curly quotes → straight, dashes → '-', anything else → '?'),
            cut to the old width, VARCHAR(n)  — Get Data makes NVARCHAR for any non-ASCII value, VARCHAR(n) otherwise
     numbers → NUMBER(19,0) = BIGINT, NUMBER(9,2) = DECIMAL(9,2) (same as NUMERIC(9,2)); dates → DATE
   Exceptions: ART_TYPE VARCHAR(4) (was 1 — it now holds the SAP article-type code, e.g. 1130);
               FIT / BODY are new (VARCHAR(50), as VW_MASTER_PRODUCT had them); FAB = M_FAB (was the table's M_FAB_1).
   Not brought (not needed in ARS): PRODUCT_ID, ERSDA, CREATE_DATE, MODIFY_DATE, FAB (M_FAB2), AVG_DENSITY, ACC_DENSITY,
   IS_GENERIC, IS_PLANNING_USE, IS_ACTIVE, MATNR. */
SELECT
    TRY_TO_NUMBER(ARTICLE_NUMBER)::NUMBER(19,0)                                                                            AS ARTICLE_NUMBER,
    LEFT(REGEXP_REPLACE(TRANSLATE(ARTICLE_DESCRIPTION, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 100)::VARCHAR(100) AS ARTICLE_DESC,
    TRY_TO_NUMBER(GEN_ARTICLE_NUMBER)::NUMBER(19,0)                                                                        AS GEN_ART_NUMBER,
    LEFT(REGEXP_REPLACE(TRANSLATE(GEN_ARTICLE_DESC, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 100)::VARCHAR(100) AS GEN_ART_DESC,
    LEFT(REGEXP_REPLACE(TRANSLATE(SEGMENT, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 10)::VARCHAR(10) AS SEG,
    LEFT(REGEXP_REPLACE(TRANSLATE(DIVISION, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS DIV,
    LEFT(REGEXP_REPLACE(TRANSLATE(SUB_DIVISION, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS SUB_DIV,
    LEFT(REGEXP_REPLACE(TRANSLATE(MAJOR_CATEGORY_DESCRIPTION, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 100)::VARCHAR(100) AS MAJ_CAT,
    LEFT(REGEXP_REPLACE(TRANSLATE(NEW_COLOR_CODE, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 35)::VARCHAR(35) AS CLR,
    LEFT(REGEXP_REPLACE(TRANSLATE(NEW_SIZE_DESC, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS SZ,
    LEFT(REGEXP_REPLACE(TRANSLATE(MERCHANDISE_CATEGORY_CODE, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 20)::VARCHAR(20) AS MC_CODE,
    LEFT(REGEXP_REPLACE(TRANSLATE(MERCHANDISE_CATEGORY_DESCRIPTION, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 40)::VARCHAR(40) AS MC_DESC,
    TRY_TO_DECIMAL(TO_VARCHAR(MRP), 9, 2)::NUMBER(9,2)                                                                     AS MRP,
    LEFT(REGEXP_REPLACE(TRANSLATE(RANGE_SEGMENT, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 2)::VARCHAR(2) AS REG_SEG,
    LEFT(REGEXP_REPLACE(TRANSLATE(ARTICLE_TYPE, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 4)::VARCHAR(4) AS ART_TYPE,
    LEFT(REGEXP_REPLACE(TRANSLATE(ATT_TYP, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 2)::VARCHAR(2) AS ATT_TYP,
    TRY_TO_NUMBER(TO_VARCHAR(VENDOR_CODE))::NUMBER(19,0)                                                                   AS VENDOR_CODE,
    LEFT(REGEXP_REPLACE(TRANSLATE(VENDOR_NAME, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 250)::VARCHAR(250) AS VENDOR_NAME,
    LEFT(REGEXP_REPLACE(TRANSLATE(VENDOR_CITY, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 150)::VARCHAR(150) AS VENDOR_CITY,
    MERGE_VENDOR_CODE::NUMBER(19,0)                                                                                        AS M_VND_CD,
    LEFT(REGEXP_REPLACE(TRANSLATE(MERGE_VENDOR_NAME, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 250)::VARCHAR(250) AS M_VND_NM,
    LEFT(REGEXP_REPLACE(TRANSLATE(MERGE_VENDOR_CITY, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 150)::VARCHAR(150) AS MERGE_VENDOR_CITY,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_MACRO_MVGR, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS MACRO_MVGR,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_MAIN_MVGR, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS MICRO_MVGR,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_BUYING_TYPE, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 20)::VARCHAR(20) AS M_BUYING_TYPE,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_FAB, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 40)::VARCHAR(40) AS FAB,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_WEAVE_1, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 20)::VARCHAR(20) AS WEAVE_1,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_FAB_MAIN_MVGR_2, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 20)::VARCHAR(20) AS WEAVE_2,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_WEAVE_3, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS WEAVE_3,
    LEFT(REGEXP_REPLACE(TRANSLATE(SSN, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 10)::VARCHAR(10) AS SSN,
    COALESCE(PAK_SZ, 1)::NUMBER(9,2)                                                                                       AS PAK_SZ,
    F_GRC_DATE::DATE                                                                                                       AS F_GRC_DATE,
    L_GRC_DATE::DATE                                                                                                       AS L_GRC_DATE,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_YARN, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS M_YARN,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_FAB_MAIN_MVGR_1, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS M_YARN_02,
    COALESCE(TRY_TO_NUMBER(TO_VARCHAR(REF_ART)), 0)::NUMBER(19,0)                                                          AS REF_ART,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_FIT, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS FIT,
    LEFT(REGEXP_REPLACE(TRANSLATE(M_BODY_STYLE, CHR(160) || CHR(8216) || CHR(8217) || CHR(8220) || CHR(8221) || CHR(8208) || CHR(8211), ' ''''""--'), '[^ -~]', '?'), 50)::VARCHAR(50) AS BODY
FROM V2RETAIL.SILVER.VW_PRODUCT_MASTER
