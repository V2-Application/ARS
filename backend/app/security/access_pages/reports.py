"""Reports — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_REPORTS"
TITLE = "Reports"

PAGES = [
    page("Report Generation", "PAGE_REPORT_GENERATION",
         "CREATE", "EDIT", "DELETE", "STATUS", "RUN",
         hints={"CREATE": "Add a report or duplicate one",
                "EDIT": "Change a report's steps, delivery and trigger",
                "DELETE": "Delete a report or runs from its history",
                "STATUS": "Enable / disable a report (On / Off)",
                "RUN": "Generate a report now (also with one-off parameters) or stop its run"},
         labels={"CREATE": "New / duplicate", "STATUS": "On / Off", "RUN": "Generate report"}),
    page("Hold Dashboard", "PAGE_HOLD_DASHBOARD", "EDIT", "UPLOAD", "EXPORT",
         hints={"EDIT": "Clear / release or revise up the hold on a row",
                "UPLOAD": "Bulk clear or revise holds from a CSV / Excel file (and its blank template)",
                "EXPORT": "Download the hold detail (CSV)"},
         labels={"EDIT": "Clear / revise hold", "UPLOAD": "Bulk clear / revise"},
         scoped=("STORE", "PRODUCT")),
    page("GAP Report", "ALLOC_READ", "EXPORT", key="GAP_REPORT",
         hints={"EXPORT": "Download the shown gap list as Excel"},
         scoped=("STORE", "PRODUCT")),
    page("UPC Store Tracking", "PAGE_UPC_TRACKING",
         "CREATE", "EDIT", "DELETE", "UPLOAD", "EXPORT",
         hints={"CREATE": "Add a store to tracking",
                "EDIT": "Change dates, status, priority, layout / display and remarks",
                "DELETE": "Remove a store and its history",
                "UPLOAD": "Upload the opening-date schedule or the bulk-update sheet (and their templates)",
                "EXPORT": "Export All, Export View, chart / table CSVs and the Excess Control files"},
         labels={"CREATE": "Add store", "UPLOAD": "Upload / bulk update"},
         scoped=("STORE",)),                       # rows are stores
    page("MSA vs Alloc Review", "PAGE_MSA_ALLOC_REVIEW", "RUN", "EXPORT",
         hints={"RUN": "Generate a batch's review (one that has none, or whose build failed)",
                "EXPORT": "Download the review Excel and every table / chart CSV or PNG"},
         labels={"RUN": "Generate review"},
         scoped=("STORE", "PRODUCT")),
    page("Grid Hierarchy", "PAGE_GRID_HIERARCHY_REPORT",
         "CREATE", "EDIT", "DELETE", "UPLOAD", "APPROVE", "EXPORT",
         codes={"EDIT": "ACT_GRID_HIER_EDIT"},
         # every change has a From date; then a To date (CREATE) or Continue = no end date (EDIT);
         # a change is submitted for approval (APPROVE) — ADMIN has every action; who approves
         # (sets, levels, rows) is set in Settings › Approvals
         hints={"CREATE": "Request changes with From and To dates (the old value comes back after To)",
                "EDIT": "Continue: request changes with no end date (they stay until someone changes them)",
                "DELETE": "Cancel a dated change that has not started",
                "UPLOAD": "Bulk upload a filled file (and its template) — it becomes a request",
                "APPROVE": "Approve, return or reject requests in your data scope when Settings › Approvals names you; "
                           "end a running dated change early",
                "EXPORT": "Download the Excel export and every table CSV"},
         labels={"CREATE": "Change with From–To dates", "EDIT": "Continue (no end date)",
                 "DELETE": "Cancel dated change", "APPROVE": "Approve / return / reject"},
         scoped=("PRODUCT",),                      # rows are MAJ_CATs
         # writes were all behind ACT_GRID_HIER_EDIT (not auto-granted); export was open to viewers;
         # approving: SUPER_ADMIN / ADMIN only until ticked
         follow={"EDIT": OFF, "CREATE": "EDIT", "DELETE": "EDIT", "UPLOAD": "EDIT", "APPROVE": OFF, "EXPORT": "VIEW"}),
    page("Grid Stock Validation", "PAGE_GRID_STOCK_VALIDATION", "EXPORT",
         hints={"EXPORT": "Download the Excel export and every table CSV"},
         scoped=("STORE", "PRODUCT")),             # MAJ_CAT rows; store drill and plan check by store
    page("MSA Option Status", "PAGE_MSA_OPTION_STATUS", "EXPORT",
         hints={"EXPORT": "Download every table of the page as CSV"},
         scoped=("STORE", "PRODUCT")),             # option rows by MAJ_CAT; store drill by store
    # who approves (sets, levels, rows) is set in Settings › Approvals — the old STATUS action is gone
    page("CONT% Plan", "PAGE_CONT_PLAN", "EDIT", "UPLOAD", "APPROVE", "EXPORT",
         hints={"EDIT": "Make CONT% plan changes, park them for approval (maker), cancel own dated changes not started",
                "UPLOAD": "Download the plans as a template and upload a filled file (checked, then a draft request)",
                "APPROVE": "Approve, return or reject parked plan changes you are an approver of "
                           "(Settings › Approvals); cancel or end dated changes",
                "EXPORT": "Download plans, requests and history (CSV)"},
         labels={"EDIT": "Make changes", "UPLOAD": "Upload plans", "APPROVE": "Approve / return / reject"},
         scoped=("STORE", "PRODUCT"),              # rows are store × MAJ_CAT plans
         # the plans feed Grid Builder and every allocation run — SUPER_ADMIN only until ticked
         follow={"EDIT": OFF, "UPLOAD": OFF, "APPROVE": OFF, "EXPORT": "VIEW"}),
    page("Size Swap", "PAGE_SWAP_SZ_REPORT", "EDIT", "EXPORT",
         hints={"EDIT": "Add, change or delete a size swap (moves MSA stock onto a plan size from the next MSA run)",
                "EXPORT": "Download the Excel export and every table CSV"},
         labels={"EDIT": "Change swaps"},
         scoped=("PRODUCT",),                      # rows are MAJ_CAT × size
         # the swap is read by every MSA run — SUPER_ADMIN only until ticked
         follow={"EDIT": OFF, "EXPORT": "VIEW"}),
    page("ALC Report", "PAGE_ALC_REPORT", "RUN", "EXPORT",
         hints={"RUN": "Rebuild the report from the latest run now (a few minutes of database reading)",
                "EXPORT": "Download every sheet's table as CSV"},
         labels={"RUN": "Rebuild report"},
         scoped=("STORE", "PRODUCT"),              # store × MAJ_CAT rows; sums from the rows in scope
         follow={"RUN": "VIEW", "EXPORT": "VIEW"}),
    # option slot plan Phase 3: what the Listing run's slot counter wrote (read only)
    page("Slot Board", "PAGE_SLOT_BOARD", "EXPORT",
         hints={"EXPORT": "Download the walls, slot lines and NO_SLOT list (CSV)"},
         scoped=("STORE", "PRODUCT"),              # store × MAJ_CAT walls
         follow={"EXPORT": "VIEW"}),
]
