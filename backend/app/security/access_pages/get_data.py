"""Get Data — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_GET_DATA"
TITLE = "Get Data"

# Edit = GET_DATA_MANAGE and Run = GET_DATA_RUN, the codes Get Data always checked (one
# permission each, shared by the pages). Nothing seeded them: only the ADMIN role (which
# get_data.py still lets in) and roles given them by hand could manage / run, so no
# action here is handed to page viewers (follow OFF, or the manage code).
PAGES = [
    page("Overview", "PAGE_GD_OVERVIEW"),
    page("Snowflake Views", "PAGE_GD_SNOWFLAKE_VIEWS", "EDIT", "DELETE", "RUN",
         codes={"EDIT": "GET_DATA_MANAGE", "RUN": "GET_DATA_RUN"},
         hints={"EDIT": "Create or change a view (one permission with Sync Jobs › Edit)",
                "DELETE": "Drop a view no sync job uses",
                "RUN": "Validate / preview SQL and objects in Snowflake (one permission with Sync Jobs › Run)"},
         labels={"EDIT": "Create / change view", "DELETE": "Drop view", "RUN": "Validate / preview"},
         follow={"EDIT": OFF, "RUN": OFF, "DELETE": "EDIT"}),
    page("Sync Jobs", "PAGE_GD_SYNC_JOBS", "CREATE", "EDIT", "DELETE", "STATUS", "RUN",
         codes={"EDIT": "GET_DATA_MANAGE", "RUN": "GET_DATA_RUN"},
         hints={"CREATE": "Add a sync job",
                "EDIT": "Change a job's source, target, load and schedule (also creates / changes views)",
                "DELETE": "Delete a job (optionally dropping its local table)",
                "STATUS": "Enable / disable a job",
                "RUN": "Run now / full reload / stop a run, check a job's source (also previews in Views)"},
         labels={"CREATE": "New job", "STATUS": "Enable / disable", "RUN": "Run now / stop"},
         follow={"EDIT": OFF, "RUN": OFF, "CREATE": "EDIT", "DELETE": "EDIT", "STATUS": "EDIT"}),
    page("Run History", "PAGE_GD_RUNS", "RUN", "EXPORT",
         codes={"RUN": "GET_DATA_RUN"},
         hints={"RUN": "Stop a running run (one permission with Sync Jobs › Run)",
                "EXPORT": "Download the run history as Excel"},
         labels={"RUN": "Stop run"},
         follow={"RUN": OFF}),
    page("Failure Tracker", "PAGE_GD_FAILURES", "EDIT", "EXPORT",
         hints={"EDIT": "Write an incident's root cause, permanent fix, owner and review status",
                "EXPORT": "Download the failure report as Excel"},
         labels={"EDIT": "Review incidents"},
         follow={"EDIT": OFF}),
    page("Archive", "PAGE_GD_ARCHIVE", "EXPORT",
         hints={"EXPORT": "Download one archived date, two dates' differences, or the changes, as Excel"}),
    page("Excel (soon)", "PAGE_GD_EXCEL"),
    page("DataV2 (soon)", "PAGE_GD_DATAV2"),
    page("SAP (soon)", "PAGE_GD_SAP"),
    page("Help", "PAGE_GD_HELP"),
]
