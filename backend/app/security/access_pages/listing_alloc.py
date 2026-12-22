"""Listing & Alloc — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_LISTING_ALLOC"
TITLE = "Listing & Alloc"

# Old codes MSA_EXECUTE, GRID_RUN, GRID_MANAGE, ALLOC_*, BDC_* exist in the DB but no
# code checks them; who holds them is unknown, so the actions below get new codes
# (follow VIEW = everyone who opens the page keeps what they can do today).
# The legacy /bdc API (no screen) is super admin only — not an action here.
PAGES = [
    page("MSA Stock Calculation", "MSA_VIEW", "RUN", "EDIT", "EXPORT", key="MSA",
         hints={"RUN": "Calculate MSA (with Auto-save) and Save to Database (ARS_MSA_*); the "
                       "parallel pipeline; cancel queued MSA storage jobs",
                "EDIT": "Save / delete filter presets; change the warehouse SLOC pools (Fresh / GRT, "
                        "active) and sync them from the stock view",
                "EXPORT": "Download the calculation results as CSV (all, or one table)"},
         labels={"RUN": "Calculate / save MSA", "EDIT": "Presets / SLOC pools"}),
    page("Grid Builder", "GRID_VIEW", "CREATE", "EDIT", "DELETE", "STATUS", "RUN", key="GRID_BUILDER",
         hints={"CREATE": "Add a new grid",
                "EDIT": "Change a grid's definition, sequence and sec-cap, and the growth matrix",
                "DELETE": "Delete a grid (drops its output table); drop orphan hierarchy columns",
                "STATUS": "Activate / deactivate a grid",
                "RUN": "Run a grid, Run All Active, Build Calc Tables, Calc Log (rebuilds the calc "
                       "tables)"},
         labels={"RUN": "Run grids"}),
    page("Merge Rules", "GRID_VIEW", "CREATE", "EDIT", "DELETE", "UPLOAD", "RUN", key="MERGE_RULES",
         hints={"CREATE": "Add a merge rule",
                "EDIT": "Change a rule's target, agg or active flag",
                "DELETE": "Delete a merge rule",
                "UPLOAD": "Bulk upload rules from a CSV (adds and changes rules; its blank template)",
                "RUN": "Refresh the derived Master_CONT_MERGE_<col> table"},
         labels={"UPLOAD": "Bulk upload", "RUN": "Refresh derived"}),
    page("Listing", "PAGE_LISTING", "RUN", "APPROVE", "EDIT", "DELETE", "EXPORT",
         hints={"RUN": "Generate listing / full pipeline, retry failed MAJ_CATs, pause / stop / "
                       "cancel / kill a running session",
                "APPROVE": "Approve or reject a parked run (approve writes alloc history and "
                           "pending allocation)",
                "EDIT": "Save listing run settings and allocation-engine config without a run "
                        "(API only; Generate saves its own settings)",
                "DELETE": "Delete a finished session and its log (Logs page); purge old parked runs",
                "EXPORT": "Download the listing as Excel, the MAJ_CAT / store-drill / store "
                          "allocation Excel files and the RDC split reports"},
         labels={"RUN": "Generate / stop", "APPROVE": "Approve / reject",
                 "EDIT": "Save run settings", "DELETE": "Delete session"},
         # summary KPIs / charts, MAJ_CAT / store / OPT / size drills, previews, parked-run
         # review, RDC split lists and the Excel export; Generate itself runs company-wide
         scoped=("STORE", "PRODUCT")),
]
