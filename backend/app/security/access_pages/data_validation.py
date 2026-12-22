"""Data Validation — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_DATA_VALIDATION"
TITLE = "Data Validation"

PAGES = [
    page("Store Sloc Validation", "STORE_SLOC_VIEW", "CREATE", "EDIT", "DELETE", "STATUS",
         key="STORE_SLOC",
         hints={"CREATE": "Add a SLOC category",
                "EDIT": "Set up a new SLOC, change a SLOC's KPI / category, rename a category or "
                        "change its stop step",
                "DELETE": "Remove an unused SLOC category",
                "STATUS": "Switch a saved SLOC Active / Inactive"},
         labels={"CREATE": "Add category", "DELETE": "Remove category"}),
    # CHECKLIST_MANAGE (in the DB, never checked by code) is not reused: these codes follow View
    page("Data Checklist", "CHECKLIST_VIEW", "CREATE", "EDIT", "DELETE", "STATUS",
         key="CHECKLIST",
         hints={"CREATE": "Add a table to the checklist",
                "EDIT": "Regroup / reorder items and mark a table done",
                "DELETE": "Remove a table from the checklist",
                "STATUS": "Activate / deactivate a checklist item"},
         labels={"CREATE": "Add table", "EDIT": "Regroup / reorder / mark done", "DELETE": "Remove table"}),
]
