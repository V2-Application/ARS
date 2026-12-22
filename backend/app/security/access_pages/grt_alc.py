"""GRT ALC — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_GRT_ALC"
TITLE = "GRT ALC"

PAGES = [
    page("Overview", "PAGE_GRT_OVERVIEW", "RUN",
         labels={"RUN": "Repair tables"},
         hints={"RUN": "Repair tables: create any missing GRT ALC table, seed default settings"}),
    page("1 · Upload Data", "PAGE_GRT_UPLOAD", "UPLOAD",
         labels={"UPLOAD": "Check & load"},
         hints={"UPLOAD": "Check and load a workbook (server path or file); cancel a check / load"}),
    page("2 · Settings", "PAGE_GRT_SETTINGS", "EDIT",
         labels={"EDIT": "Save settings"},
         hints={"EDIT": "Save settings, reset them to the defaults"}),
    page("3 · Build MBQ", "PAGE_GRT_MBQ", "RUN", scoped=("STORE", "PRODUCT"),
         labels={"RUN": "Build MBQ"},
         hints={"RUN": "Build the MBQ demand table; cancel a running build"}),
    page("4 · Run Allocation", "PAGE_GRT_RUN", "RUN", "DELETE",
         labels={"RUN": "Run allocation", "DELETE": "Delete session"},
         hints={"RUN": "Start a run or dry run; cancel a running one",
                "DELETE": "Delete a session from the run page's list"}),
    page("5 · Sessions & Pick List", "PAGE_GRT_SESSIONS", "DELETE", "EXPORT", scoped=("STORE", "PRODUCT"),
         labels={"DELETE": "Delete session", "EXPORT": "Pick list"},
         hints={"DELETE": "Delete a session (lines, picks and its export files)",
                "EXPORT": "Download the pick-list workbook, pick list CSV, leftover CSV"}),
    page("Gap Report", "PAGE_GRT_GAP_REPORT", "EXPORT", scoped=("STORE", "PRODUCT"),
         hints={"EXPORT": "Download the gap workbook or one sheet as CSV"}),
    page("Store × Article Extract", "PAGE_GRT_EXTRACT", "EXPORT", scoped=("STORE", "PRODUCT"),
         hints={"EXPORT": "Download the extract (CSV / xlsx)"}),
    page("Help", "PAGE_GRT_HELP"),
]
