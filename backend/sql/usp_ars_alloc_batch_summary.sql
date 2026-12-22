/* ============================================================================
   usp_ars_alloc_batch_summary — allocation BATCH summary by DIV / SUB_DIV /
   STATUS / MAJ_CAT, combining the worker queue, the MSA the batch ran
   against and the leftover store requirement.

   One row per (DIV, SUB_DIV, STATUS, MAJ_CAT) for one allocation batch:
     what the batch shipped  (ARS_ALLOC_MAJCAT_QUEUE)
     what was available      (ARS_MSA_TOTAL snapshot of the same run)
     what is still unmet     (ARS_LISTING_WORKING snapshot, MJ_REQ_REM)

   Params (all optional, NULL = no filter):
     @BATCH_ID  NULL/'' = the LATEST batch by CREATED_AT. Resolved by
                CREATED_AT, not MAX(BATCH_ID): batch ids are not all sortable
                timestamps (e.g. 'FV_B2_allON_145423' sorts above a 2026 id).
     @DIV, @SUB_DIV, @MAJ_CAT, @STATUS

   Sources / grain:
     ARS_ALLOC_MAJCAT_QUEUE      — the batch. PK (BATCH_ID, MAJ_CAT): ONE row
                                   per MAJ_CAT; a retry updates that row.
     vw_master_product           — DIV / SUB_DIV per MAJ_CAT.
     ARS_MSA_TOTAL_*             — MSA_QTY = SUM(FNL_Q) per MAJ_CAT.
     ARS_LISTING_WORKING_*       — MJ_REQ_REM, keyed by SESSION_ID. The batch's
                                   BATCH_ID IS that SESSION_ID — same run id.

   Where a run's snapshots live (parked_history.py): a finished run is copied
   to *_PARKED (PARK_STATUS='PARKED'); Approve moves it to *_HISTORY and
   deletes it from PARKED; Reject leaves it in PARKED as 'REJECTED'; Revert
   moves it back. Both are purged after their TTL. So every snapshot is read
   HISTORY first, then PARKED / REJECTED; REM_SRC and MSA_SRC say which.

   ⚠ MSA_QTY is the MSA THIS RUN SAW, not the live table. Approving a batch
     nets its ship out of live ARS_MSA_TOTAL.FNL_Q (Pend ALC moves MSA live),
     so live FNL_Q = run-time FNL_Q − SHIP_QTY: dividing by it pushed SHIP_PCT
     past 100% (103 of 347 MAJ_CATs on batch 20261022_165415_507, MW_CAP 416%
     instead of 80.6%) and to NULL where the batch shipped everything. Live
     ARS_MSA_TOTAL (latest sequence_id) is used only when neither snapshot
     exists — a run still in flight, or one already purged — and MSA_SRC =
     'LIVE' flags it. SHIP_PCT can still pass 100% when ship was drawn from
     hold (FROM_HOLD_QTY), which is not part of FNL_Q.

   MJ_REQ_REM semantics: it starts as MJ_REQ on every listing row and the walk
   (RL -> TBC -> TBL) drains it as options ship. After the walk it is
   recomputed on every LISTED_FLAG = 1 row as MAX(MJ_REQ − Σ final SHIP_QTY of
   the store × MAJ_CAT, 0) (rule_engine_pandas.py, post-waterfall refund), so
   all listed rows of a store carry the same final value. Unlisted rows keep
   MJ_REQ, which is never smaller, so MIN per store returns the final value —
   and for a store with nothing listed, its whole MJ_REQ. This proc takes MIN
   per store and SUMs across stores. Over-shipment (ship > MJ_REQ) is floored
   to 0, so it never offsets another store's shortfall.
     STORE_CNT    = stores in the batch's listing for the MAJ_CAT (every grid
                    store, listed or not) — NOT the short stores.
     STORES_SHORT = how many of those stores still have MJ_REQ_REM > 0.
   With no listing snapshot (REM_SRC NULL) the three are NULL, not 0 — a 0
   would read as "every store met".

   ⚠ vw_master_product is DEDUPED to one DIV/SUB_DIV per MAJ_CAT with MAX.
     A plain DISTINCT join fans out — 2,025 distinct (MAJ_CAT,DIV,SUB_DIV) rows
     against 1,897 distinct MAJ_CAT, with some (CREPE, JAQUARD, IMP, NET)
     carrying 6 combinations each. Those are fabric-ish values that have not yet
     appeared as an allocation MAJ_CAT — measured inflation on batch
     20261005_124520_655 was 0 rows / 0 pcs — but if one ever does, an
     un-deduped join silently multiplies its SHIP_QTY by 6.

   Output columns:
     CNT          1 (one queue row per MAJ_CAT)
     OPT_COUNT    ARS_ALLOC_WORKING rows of the MAJ_CAT when the queue was
                  seeded (store × option × size lines) — a count, not a qty
     SHIP_QTY / HOLD_QTY  worker totals for the MAJ_CAT
     MSA_QTY / SHIP_PCT   run-time FNL_Q and SHIP_QTY / MSA_QTY × 100
     MJ_REQ_REM / STORE_CNT / STORES_SHORT  as above
     REM_SRC      HISTORY | PARKED | REJECTED | NULL (no listing snapshot)
     MSA_SRC      HISTORY | PARKED | REJECTED | LIVE

   Examples:
     EXEC dbo.usp_ars_alloc_batch_summary;
     EXEC dbo.usp_ars_alloc_batch_summary @BATCH_ID = N'20261022_165415_507';
     EXEC dbo.usp_ars_alloc_batch_summary @DIV = N'MENS';
   ============================================================================ */
CREATE OR ALTER PROCEDURE dbo.usp_ars_alloc_batch_summary
    @BATCH_ID NVARCHAR(100) = NULL,
    @DIV      NVARCHAR(100) = NULL,
    @SUB_DIV  NVARCHAR(100) = NULL,
    @MAJ_CAT  NVARCHAR(100) = NULL,
    @STATUS   NVARCHAR(50)  = NULL
AS
BEGIN
    SET NOCOUNT ON;

    -- Resolve the batch once; every CTE scopes to it.
    DECLARE @bid NVARCHAR(100) = NULLIF(LTRIM(RTRIM(ISNULL(@BATCH_ID, ''))), '');
    IF @bid IS NULL
        SELECT TOP 1 @bid = BATCH_ID
        FROM ARS_ALLOC_MAJCAT_QUEUE WITH (NOLOCK)
        GROUP BY BATCH_ID
        ORDER BY MAX(CREATED_AT) DESC;

    -- Which snapshot holds this run (see header). Index seeks on SESSION_ID.
    DECLARE @rem_src NVARCHAR(20) =
        CASE WHEN EXISTS (SELECT 1 FROM ARS_LISTING_WORKING_HISTORY WITH (NOLOCK)
                          WHERE SESSION_ID = @bid)
             THEN N'HISTORY'
             ELSE (SELECT TOP 1 PARK_STATUS FROM ARS_LISTING_WORKING_PARKED WITH (NOLOCK)
                   WHERE SESSION_ID = @bid AND PARK_STATUS IN (N'PARKED', N'REJECTED')
                   ORDER BY CASE PARK_STATUS WHEN N'PARKED' THEN 0 ELSE 1 END)
        END;
    DECLARE @msa_src NVARCHAR(20) =
        CASE WHEN EXISTS (SELECT 1 FROM ARS_MSA_TOTAL_HISTORY WITH (NOLOCK)
                          WHERE SESSION_ID = @bid)
             THEN N'HISTORY'
             ELSE ISNULL((SELECT TOP 1 PARK_STATUS FROM ARS_MSA_TOTAL_PARKED WITH (NOLOCK)
                          WHERE SESSION_ID = @bid AND PARK_STATUS IN (N'PARKED', N'REJECTED')
                          ORDER BY CASE PARK_STATUS WHEN N'PARKED' THEN 0 ELSE 1 END),
                         N'LIVE')
        END;

    ;WITH prod AS (        -- ONE DIV/SUB_DIV per MAJ_CAT (see fan-out note above)
        SELECT MAJ_CAT,
               MAX(DIV)     AS DIV,
               MAX(SUB_DIV) AS SUB_DIV
        FROM vw_master_product WITH (NOLOCK)
        GROUP BY MAJ_CAT
    ),
    msa_rows AS (          -- the MSA this run saw; only the @msa_src branch reads
        SELECT MAJ_CAT, FNL_Q
        FROM ARS_MSA_TOTAL_HISTORY WITH (NOLOCK)
        WHERE @msa_src = N'HISTORY' AND SESSION_ID = @bid
        UNION ALL
        SELECT MAJ_CAT, FNL_Q
        FROM ARS_MSA_TOTAL_PARKED WITH (NOLOCK)
        WHERE @msa_src IN (N'PARKED', N'REJECTED')
          AND SESSION_ID = @bid AND PARK_STATUS = @msa_src
        UNION ALL
        SELECT MAJ_CAT, FNL_Q
        FROM ARS_MSA_TOTAL WITH (NOLOCK)
        WHERE @msa_src = N'LIVE'
          AND sequence_id = (SELECT MAX(sequence_id) FROM ARS_MSA_TOTAL WITH (NOLOCK))
    ),
    msa AS (
        SELECT MAJ_CAT, SUM(CAST(ISNULL(FNL_Q, 0) AS FLOAT)) AS MSA_QTY
        FROM msa_rows
        GROUP BY MAJ_CAT
    ),
    lw AS (                -- this run's listing rows; only the @rem_src branch reads
        SELECT WERKS, MAJ_CAT, MJ_REQ_REM
        FROM ARS_LISTING_WORKING_HISTORY WITH (NOLOCK)
        WHERE @rem_src = N'HISTORY' AND SESSION_ID = @bid
          AND (@MAJ_CAT IS NULL OR MAJ_CAT = @MAJ_CAT)
        UNION ALL
        SELECT WERKS, MAJ_CAT, MJ_REQ_REM
        FROM ARS_LISTING_WORKING_PARKED WITH (NOLOCK)
        WHERE @rem_src IN (N'PARKED', N'REJECTED')
          AND SESSION_ID = @bid AND PARK_STATUS = @rem_src
          AND (@MAJ_CAT IS NULL OR MAJ_CAT = @MAJ_CAT)
    ),
    rem_store AS (         -- per-store leftover requirement (see MIN note above)
        SELECT WERKS, MAJ_CAT,
               MIN(CAST(ISNULL(MJ_REQ_REM, 0) AS FLOAT)) AS REM
        FROM lw
        GROUP BY WERKS, MAJ_CAT
    ),
    rem AS (               -- rolled to MAJ_CAT
        SELECT MAJ_CAT,
               SUM(REM)                                  AS MJ_REQ_REM,
               COUNT(*)                                  AS STORE_CNT,
               SUM(CASE WHEN REM > 0 THEN 1 ELSE 0 END)  AS STORES_SHORT
        FROM rem_store
        GROUP BY MAJ_CAT
    )
    SELECT
        @bid                                     AS BATCH_ID,
        p.DIV,
        p.SUB_DIV,
        a.STATUS,
        a.MAJ_CAT,
        COUNT(*)                                 AS CNT,
        SUM(ISNULL(a.OPT_COUNT, 0))              AS OPT_COUNT,
        SUM(ISNULL(a.SHIP_QTY,  0))              AS SHIP_QTY,
        SUM(ISNULL(a.HOLD_QTY,  0))              AS HOLD_QTY,
        MAX(ISNULL(msa.MSA_QTY, 0))              AS MSA_QTY,
        ROUND(SUM(ISNULL(a.SHIP_QTY, 0))
              / NULLIF(MAX(msa.MSA_QTY), 0) * 100, 2) AS SHIP_PCT,
        -- MJ_REQ_REM/STORE_CNT are per-MAJ_CAT attributes: MAX (repeated), never SUM.
        -- NULL (not 0) when the run has no listing snapshot to read.
        CASE WHEN @rem_src IS NULL THEN NULL ELSE MAX(ISNULL(r.MJ_REQ_REM,   0)) END AS MJ_REQ_REM,
        CASE WHEN @rem_src IS NULL THEN NULL ELSE MAX(ISNULL(r.STORE_CNT,    0)) END AS STORE_CNT,
        CASE WHEN @rem_src IS NULL THEN NULL ELSE MAX(ISNULL(r.STORES_SHORT, 0)) END AS STORES_SHORT,
        @rem_src                                 AS REM_SRC,
        @msa_src                                 AS MSA_SRC
    FROM ARS_ALLOC_MAJCAT_QUEUE a WITH (NOLOCK)
    LEFT JOIN prod p   ON p.MAJ_CAT   = a.MAJ_CAT
    LEFT JOIN msa      ON msa.MAJ_CAT = a.MAJ_CAT
    LEFT JOIN rem r    ON r.MAJ_CAT   = a.MAJ_CAT
    WHERE a.BATCH_ID = @bid
      AND (@DIV     IS NULL OR p.DIV      = @DIV)
      AND (@SUB_DIV IS NULL OR p.SUB_DIV  = @SUB_DIV)
      AND (@MAJ_CAT IS NULL OR a.MAJ_CAT  = @MAJ_CAT)
      AND (@STATUS  IS NULL OR a.STATUS   = @STATUS)
    GROUP BY p.DIV, p.SUB_DIV, a.STATUS, a.MAJ_CAT
    ORDER BY MAX(ISNULL(msa.MSA_QTY, 0)) DESC
    OPTION (RECOMPILE);   -- folds @rem_src/@msa_src so only one branch of each
                          -- UNION is read, and the (@p IS NULL OR col=@p) filters seek
END
GO
