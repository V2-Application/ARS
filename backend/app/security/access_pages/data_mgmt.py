"""Data Management — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_DATA_MGMT"
TITLE = "Data Management"

PAGES = [
    page("All Tables", "DATA_VIEW", "EDIT", "DELETE", "EXPORT", "LIST_DB", key="TABLES",
         codes={"EDIT": "DATA_EDIT", "DELETE": "TABLE_DELETE", "LIST_DB": "TABLE_READ"},
         hints={"EDIT": "Edit rows in a table", "DELETE": "Drop / truncate a table",
                "EXPORT": "Table data grid: download the loaded rows as CSV, copy them to the clipboard",
                "LIST_DB": "List every database table"},
         labels={"DELETE": "Delete table", "EXPORT": "CSV / copy", "LIST_DB": "List DB tables"},
         scoped=("STORE", "PRODUCT")),      # table data page: rows by ST_CD / MAJ_CAT, column permissions
    page("Create Table", "TABLE_CREATE", "CREATE", key="CREATE_TABLE",
         hints={"CREATE": "Create a new table (manual schema or from a file; loading the "
                          "file's rows also needs Upload Data › Upload)"},
         labels={"CREATE": "Create table"}),
    page("Upload Data", "DATA_UPLOAD", "DELETE", "UPLOAD", key="UPLOAD_DATA",
         hints={"UPLOAD": "Upsert a CSV / Excel file into a table (and its blank template); "
                          "cancel own upload jobs",
                "DELETE": "Delete mode (remove the file's rows from the table); delete upload job records"},
         labels={"UPLOAD": "Upsert file", "DELETE": "Delete mode"}),
    page("Export Data", "DATA_EXPORT", "EDIT", "EXPORT", key="EXPORT_DATA",
         hints={"EXPORT": "Start an export, download / delete export files",
                "EDIT": "Change export settings (rows per file, auto-split, hierarchies)"},
         labels={"EDIT": "Export settings"},
         scoped=("STORE", "PRODUCT")),      # preview, jobs and the /export stream
    page("Jobs Dashboard", "JOBS_VIEW", "RUN", key="JOBS",
         hints={"RUN": "Stop / cancel upload, export and MSA jobs"},
         labels={"RUN": "Stop / cancel jobs"}),
    page("Data Editor", "DATA_EDITOR", "CREATE", "EDIT", "DELETE", "EXPORT",
         codes={"EDIT": "DATA_EDIT", "DELETE": "DATA_DELETE"},
         hints={"CREATE": "Add new rows (Add Row)", "EDIT": "Edit cells, Save All",
                "DELETE": "Delete the selected rows", "EXPORT": "Download the loaded rows as CSV"},
         labels={"CREATE": "Add Row", "DELETE": "Delete Selected"},
         scoped=("STORE", "PRODUCT"),       # reads, counts and filter values (writes are not limited)
         follow={"CREATE": "EDIT",        # Add Row saved through the DATA_EDIT-gated upsert
                 "DELETE": OFF}),         # the delete button was super-admin only
    page("Data Dictionary", "PAGE_DATA_DICTIONARY", "CREATE", "EDIT", "DELETE", "EXPORT",
         hints={"CREATE": "Add an entry", "EDIT": "Edit an entry", "DELETE": "Delete an entry",
                "EXPORT": "Download the dictionary as Excel"},
         labels={"CREATE": "Add entry"}),
]
