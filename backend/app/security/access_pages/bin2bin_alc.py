"""BIN2BIN ALC — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_BIN2BIN_ALC"
TITLE = "BIN2BIN ALC"

# EXPORT on a page covers its server downloads and every table's Export button on it
# (frontend Sz1Ui DataTable follows the page it sits on). Overview has no page of
# its own: its tables export under Prepare (LQUA / GRT bins) and Sessions (recent runs).
PAGES = [
    page("Overview", None),
    page("1 · Prepare Inputs", "PAGE_BBA_PREPARE", "RUN", "EXPORT", scoped=("STORE", "PRODUCT"),
         labels={"RUN": "Build inputs"},
         hints={"RUN": "Build the store list, bin inventory and requirement; freeze the pack; cancel a build",
                "EXPORT": "Store list, bins, requirement and coverage tables; Overview's LQUA / GRT tables (CSV)"}),
    page("2 · Run Allocation", "PAGE_BBA_RUN", "RUN", "EXPORT",
         labels={"RUN": "Run / pause / stop"},
         hints={"RUN": "Start a run or dry run; pause / resume / stop / cancel it",
                "EXPORT": "The threshold-sweep table (CSV)"}),
    page("3 · Sessions & Review", "PAGE_BBA_SESSIONS", "DELETE", "EXPORT", scoped=("STORE", "PRODUCT"),
         labels={"DELETE": "Delete session"},
         hints={"DELETE": "Delete a session",
                "EXPORT": "Aligned / unaligned / stores CSV and the session tables; Overview's recent sessions"}),
    page("4 · Approve & Release", "PAGE_BBA_APPROVE", "APPROVE", "EXPORT", scoped=("STORE", "PRODUCT"),
         codes={"APPROVE": "ACT_BBA_APPROVE"},
         labels={"APPROVE": "Approve / revert / release", "EXPORT": "Transfer list"},
         hints={"APPROVE": "Approve / revert / discard into Pend ALC, release bin locks",
                "EXPORT": "Download the warehouse transfer list (CSV / xlsx); the page's tables (CSV)"},
         follow={"APPROVE": OFF}),
    page("Settings", "PAGE_BBA_SETTINGS", "EDIT",
         labels={"EDIT": "Save settings"},
         hints={"EDIT": "Save settings, reset them to the defaults; repair tables"}),
    page("Help", "PAGE_BBA_HELP"),
]
