"""FA & CONS — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_FA_CONS"
TITLE = "FA & CONS"

PAGES = [
    page("SLOC Settings", "PAGE_FA_SLOC_SETTINGS", "STATUS", "EXPORT",
         hints={"STATUS": "Switch SLOCs on / off per stream and save",
                "EXPORT": "Download a SLOC list as CSV (built in the browser)"},
         labels={"STATUS": "SLOC on / off", "EXPORT": "Export CSV"}),
    page("Stock & MSA", "PAGE_FA_STOCK", "RUN", "EXPORT",
         hints={"RUN": "Run the FA / CONS stock & DC-pool calculation",
                "EXPORT": "Download the stock grid as CSV (built in the browser)"},
         labels={"RUN": "Calculate", "EXPORT": "Export CSV"},
         scoped=("STORE", "PRODUCT")),  # store rows by store + MAJ_CAT, DC-pool rows by MAJ_CAT; export is built from them
    page("MBQ Master", "PAGE_FA_MBQ_MASTER", "EDIT", "DELETE", "UPLOAD", "APPROVE", "EXPORT",
         hints={"EDIT": "Change a single MBQ row or a ref article's Central / Local type",
                "DELETE": "Inactivate an MBQ row: MBQ_Q 0, hidden, history kept (reason required)",
                "UPLOAD": "Upload an MBQ sheet (preview, download, send for approval; an admin's own upload is written at once)",
                "APPROVE": "Approve / reject an MBQ upload (your own too) — it is written only then; your own new uploads are written at once and admins are told",
                "EXPORT": "Download the MBQ master, an upload's rows and the Change Review as Excel"},
         labels={"UPLOAD": "Upload MBQ", "APPROVE": "Approve uploads", "DELETE": "Inactivate"},
         follow={"APPROVE": OFF},   # new 2026-11-20: Super Admin only until ticked
         scoped=("STORE", "PRODUCT")),  # MBQ rows, tiles, history, Change Review + both Excel exports
    page("Store Master", "PAGE_FA_STORE_LIST", "CREATE", "EDIT", "DELETE", "UPLOAD", "EXPORT",
         hints={"CREATE": "Add a store (one, the missing ones, or new ones in a file) to the FA & CONS Store Master",
                "EDIT": "Set a store ACTIVE 1 / 0 (FA and CONS) and its own CONS days",
                "DELETE": "Remove a store from the FA & CONS Store Master",
                "UPLOAD": "Upload a store file (ST_CD, ACTIVE 1 / 0, CONS_DAYS)",
                "EXPORT": "Download the store master as CSV (built in the browser)"},
         labels={"CREATE": "Add store", "EDIT": "Edit active", "DELETE": "Remove", "UPLOAD": "Upload list",
                 "EXPORT": "Export CSV"},
         follow={"EDIT": "CREATE"},   # new 2026-11-30: whoever could add stores can set a store active 1 / 0
         scoped=("STORE",)),  # list, tiles, history (was "UPC Store List")
    page("Allocation", "PAGE_FA_ALLOCATION", "EDIT", "RUN", "APPROVE", "SETTINGS", "EXPORT",
         hints={"EDIT": "Save a manual article split for a ref line",
                "RUN": "Run a FA / CONS allocation session, submit it for approval or cancel it",
                "APPROVE": "Approve a submitted session (its lines move to Pending) or reject it — your own too (admins are told)",
                "SETTINGS": "Change the FA & CONS rules: pack rounding, article split order, stock age allowed",
                "EXPORT": "Download a session's allocation lines as CSV (built in the browser)"},
         labels={"EDIT": "Article split", "RUN": "Run / submit", "APPROVE": "Approve session",
                 "SETTINGS": "Change rules", "EXPORT": "Export CSV"},
         follow={"APPROVE": OFF, "SETTINGS": OFF},   # new 2026-11-20: Super Admin only until ticked
         scoped=("STORE", "PRODUCT")),  # a session's ref lines + the article picker (session list keeps stored totals)
    # Pending Alloc (PAGE_FA_PENDING) and Gap Report (PAGE_FA_GAP_REPORT) removed 2026-11-30 — FA & CONS pending is
    # managed in Pending Allocation (Reconciliation, DO entry, Adhoc Close, Generate BDC, Manual Entry).
    page("Help", "PAGE_FA_HELP"),
]
