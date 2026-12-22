"""Pending Allocation — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_PEND_ALC"
TITLE = "Pending Allocation"

PAGES = [
    # Overview (PAGE_PEND_OVERVIEW) and Report (REPORTS_PEND_ALC) removed 2026-11-24 (user) — their
    # MODE / SOURCE / MAJ_CAT tables are on Reconciliation; old links open Reconciliation.
    page("Pending Trend", "PAGE_PEND_TREND", "EXPORT",
         hints={"EXPORT": "Download the trend table and the pending rows behind a figure as CSV"},
         labels={"EXPORT": "Download CSV"},
         scoped=("STORE", "PRODUCT")),  # trend, chart, drills and rows all count only the user's stores / MAJ_CATs
    page("Manual Entry", "PAGE_PEND_MANUAL_ENTRY", "CREATE", "APPROVE",
         hints={"CREATE": "Submit manual pending-allocation rows (typed or from a CSV) — only rows that pass the "
                          "stock + MAJ_CAT need check are saved",
                "APPROVE": "Approve rows that fail the stock / MAJ_CAT need check and save them as they are, "
                           "without correcting them; when Manual Entry has a row in Settings › Approvals, also "
                           "approve / return / reject manual upload requests (ADMIN and SUPER_ADMIN always may)"},
         labels={"CREATE": "Submit manual allocation", "APPROVE": "Approve without correction"},
         # rows over the stock / MAJ_CAT need check — SUPER_ADMIN only until ticked (ADMIN passes as an admin)
         follow={"APPROVE": OFF}),
    page("Adhoc Close", "PAGE_PEND_ADHOC_CLOSE", "DELETE",
         hints={"DELETE": "Adhoc-close open pending rows and cancel their open BDC (typed rows or a file, or from the "
                         "Reconciliation and BDC Hold gap reports)"},
         labels={"DELETE": "Close rows"}),
    page("Daily DO Entry", "PAGE_PEND_DO_ENTRY", "CREATE",
         hints={"CREATE": "Submit DO quantities (typed or from a CSV) — deducts open pending"},
         labels={"CREATE": "Submit DO update"},
         scoped=("STORE", "PRODUCT")),  # DO history list and the target-session picker (the DO update itself is not limited)
    # Generate BDC moved to its own page 2026-11-23; RUN keeps Reconciliation's old
    # code (PAGE_PEND_RECO.RUN), so everyone who could generate before still can.
    page("Generate BDC", "PAGE_PEND_BDC_GENERATE", "RUN",
         codes={"RUN": "PAGE_PEND_RECO.RUN"},
         hints={"RUN": "Generate BDC (FRESH or GRT) — stamps open pending of the stores given "
                       "and downloads the BDC files (ZIP)"},
         labels={"RUN": "Generate BDC"}),  # company-wide: the BDC is not limited by data scope
    # BDC Check (2026-11-30): a BDC against SAP ZSTODO5's upload rules — read only (it writes only its own
    # check tables), so RUN / EXPORT go to everyone who can open it.
    page("BDC Check", "PAGE_PEND_BDC_CHECK", "RUN", "EXPORT",
         hints={"RUN": "Check BDCs against SAP's ZSTODO5 rules (store / article master, MAP, article extended at "
                       "RDC / hub / store, pick-bin stock) — reads Snowflake and SAP, changes nothing",
                "EXPORT": "Download the check report (Excel: summary, every issue, a fix list per team)"},
         labels={"RUN": "Run check", "EXPORT": "Download report"}),
    page("BDC Hold", "PAGE_PEND_BDC_HOLD", "CREATE", "EDIT", "DELETE", "UPLOAD", "EXPORT",
         hints={"CREATE": "Add hold rules (store × MAJ_CAT, store × division, article; permanent or for a "
                          "period) — Generate BDC then leaves those lines out",
                "EDIT": "Change a hold rule's period (from / to) or note",
                "DELETE": "Delete hold rules — their lines go into the next BDC again",
                "UPLOAD": "Add hold rules from an Excel / CSV file (template on the page; every row checked "
                          "first) — giving rules already there the file's period also needs Edit",
                "EXPORT": "Download the rules, the gap report and the change log as CSV, and the ready "
                          "Adhoc Close file of the held rows"},
         labels={"CREATE": "Add hold", "DELETE": "Remove hold", "UPLOAD": "Upload holds"},
         # changing a hold changes what is dispatched: SUPER_ADMIN only until ticked in Settings › Roles;
         # Upload goes to whoever may add holds when the code is first created
         follow={"CREATE": OFF, "EDIT": OFF, "DELETE": OFF, "UPLOAD": "CREATE"}),
    page("Reconciliation", "PAGE_PEND_RECO", "EXPORT",
         hints={"EXPORT": "Download the tile / filtered detail CSVs, the Pend vs MSA gap CSV "
                          "and the Dispatch control gap Excel"},
         scoped=("STORE", "PRODUCT")),  # tiles, sessions, detail, gaps, every export
    page("Open BDC Report", "PAGE_PEND_OPEN_BDC", "EXPORT", "CLOSE",
         hints={"EXPORT": "Export the BDC history view to CSV and re-download an allocation's SAP file",
                "CLOSE": "Close open BDC lines SAP will not make a DO for (whole BDC NOs or ticked lines, "
                         "with remarks) — their pending goes into the next BDC again; undo from Operations Log"},
         labels={"EXPORT": "Export / re-download", "CLOSE": "Close open BDC"},
         # closing changes what the next BDC sends: SUPER_ADMIN only until ticked in Settings › Roles
         follow={"CLOSE": OFF},
         scoped=("STORE", "PRODUCT")),  # rows, allocation chips, CSV; SAP re-download refused if the BDC has lines outside
    page("BDC Schedule", "PAGE_PEND_BDC_SCHEDULE", "CREATE", "EDIT", "DELETE", "STATUS", "EXPORT",
         hints={"CREATE": "Add a store's schedule (new row, CSV import or a MISSING store)",
                "EDIT": "Change a store's Mon–Sat days or name",
                "DELETE": "Delete a store's schedule",
                "STATUS": "Mark a store's schedule active / inactive",
                "EXPORT": "Download the schedule table / change history as CSV (shown or all rows)"},
         labels={"CREATE": "Add store"},
         scoped=("STORE",)),  # schedule rows
    page("Schedule Audit", "PAGE_PEND_SCHEDULE_AUDIT",
         scoped=("STORE",)),  # audit rows
    page("Operations Log", "PAGE_PEND_OPERATIONS", "DELETE", "RUN",
         hints={"DELETE": "Revert (undo) a logged BDC / DO / Manual / Approve / Adhoc-close operation",
                "RUN": "Run the BDC repair tools (backfill historical BDCs, recover / close orphan BDC history)"},
         labels={"DELETE": "Revert", "RUN": "BDC repair tools"}),
]
