"""Master — input masters that steer allocation (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_MASTER"
TITLE = "Master"

PAGES = [
    page("Size A Articles", "PAGE_SZ_A_VAR_ART", "CREATE", "EDIT", "DELETE", "UPLOAD", "APPROVE", "EXPORT",
         hints={"CREATE": "Add VAR_ARTs to the Size A list (allocation gives each the option's full MBQ)",
                "EDIT": "Change the period (From / To / till stock end) of listed VAR_ARTs, or reactivate "
                        "ones that ended at stock end (e.g. restocked)",
                "DELETE": "Remove VAR_ARTs from the Size A list (they go back to their size plan)",
                "UPLOAD": "Upload a VAR_ART file (and its template) — add, or replace the list",
                "APPROVE": "Approve, return or reject Size A requests in your data scope when Settings › Approvals names you",
                "EXPORT": "Download the list and its history (Excel) and every table CSV"},
         labels={"CREATE": "Add VAR_ART", "EDIT": "Set period / reactivate", "DELETE": "Remove VAR_ART",
                 "UPLOAD": "Upload list", "APPROVE": "Approve / return / reject"},
         scoped=("PRODUCT",),                      # rows are VAR_ARTs of a MAJ_CAT
         # the list is read by every allocation run — SUPER_ADMIN only until ticked; every save is a
         # request approved per Settings › Approvals (ADMIN / SUPER_ADMIN approve anything)
         follow={"CREATE": OFF, "EDIT": OFF, "DELETE": OFF, "UPLOAD": OFF, "APPROVE": OFF, "EXPORT": "VIEW"}),
]
