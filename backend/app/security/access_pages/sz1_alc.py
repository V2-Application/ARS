"""1SZ ALC — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_1SZ_ALC"
TITLE = "1SZ ALC"

# EXPORT on a page covers its server CSVs and every table's Export button on it
# (frontend Sz1Ui DataTable follows the page it sits on).
PAGES = [
    # Prepare opens with any of its tab codes (navRegistry `perms`)
    page("Overview", None),
    page("Prepare", "PAGE_1SZ_BASE", "RUN", "DELETE", "EXPORT", scoped=("STORE", "PRODUCT"),
         labels={"RUN": "Generate", "DELETE": "Clear history"},
         hints={"RUN": "Supply tab: generate Step 1 (SZ Base); re-apply balances",
                "DELETE": "Supply tab: clear the older Step 1 build history",
                "EXPORT": "Supply tab: export the SZ Base table, its readiness lists and tables (CSV)"}),
    page("Prepare › Demand", "PAGE_1SZ_REQ", "RUN", "DELETE", "EXPORT", menu=False, scoped=("STORE", "PRODUCT"),
         labels={"RUN": "Generate", "DELETE": "Clear history"},
         hints={"RUN": "Generate Step 2 (ST/MJ/SZ requirement); re-apply balances",
                "DELETE": "Clear the older Step 2 build history",
                "EXPORT": "Export the requirement table, its readiness lists and tables (CSV)"}),
    page("Prepare › Gap", "PAGE_1SZ_GAP", "EXPORT", menu=False, scoped=("STORE", "PRODUCT"),
         hints={"EXPORT": "Download the CONT gap lines and the data-quality findings; the tab's tables (CSV)"}),
    page("Plan a run", "PAGE_1SZ_RUN", "RUN", "EXPORT", scoped=("STORE", "PRODUCT"),
         labels={"RUN": "Run allocation"},
         hints={"RUN": "Start a run (it parks as a session); cancel a running one",
                "EXPORT": "Store check, preview and recent-session tables, run readiness lists (CSV; also on Overview)"}),
    page("Sessions", "PAGE_1SZ_SESSIONS", "APPROVE", "RUN", "EDIT", "DELETE", "EXPORT", scoped=("STORE", "PRODUCT"),
         codes={"APPROVE": "ACT_1SZ_APPROVE"},
         labels={"APPROVE": "Approve / revert", "RUN": "Re-fit", "EDIT": "Remove stores", "DELETE": "Discard / delete"},
         hints={"APPROVE": "Approve / revert sessions into Pend ALC",
                "RUN": "Re-fit a parked session: discard it and run its stores again on today's stock",
                "EDIT": "Remove stores from a parked session",
                "DELETE": "Discard a parked session; delete a closed one",
                "EXPORT": "Download a session's lines; the page's tables (CSV)"},
         follow={"APPROVE": OFF}),
    page("Settings", "PAGE_1SZ_BASE", "EDIT", "EXPORT", key="PAGE_1SZ_SETTINGS",
         labels={"EDIT": "Save rules"},
         hints={"EDIT": "Save the Step 1 rule settings (R1–R4), reset them to the defaults; repair tables",
                "EXPORT": "The rule-preview tables (CSV)"}),
    page("Help", "PAGE_1SZ_HELP"),
]
