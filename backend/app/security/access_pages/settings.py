"""Settings — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_SETTINGS"
TITLE = "Settings"

PAGES = [
    # Tabs: Database / Email / WhatsApp / SMS / Application / Table Permissions / UI save → Edit;
    # Backup → Run (take) / Delete; Snowflake → SNOWFLAKE; SAP → SAP › Connection › Edit;
    # Danger Zone reset and the WhatsApp access token stay SUPER_ADMIN (business rule).
    page("App Settings", "ADMIN_SETTINGS", "EDIT", "DELETE", "RUN", "SNOWFLAKE", key="APP_SETTINGS",
         hints={"EDIT": "Save settings on every tab (database, email, WhatsApp, SMS, application, UI, "
                        "table permissions); send a test email / WhatsApp",
                "DELETE": "Delete a database backup file",
                "RUN": "Take a database backup",
                "SNOWFLAKE": "Snowflake tab: save the app-wide Snowflake connection (used by SAP's "
                             "Snowflake door and Report Generation)"},
         labels={"EDIT": "Save settings", "DELETE": "Delete backup", "RUN": "Take backup",
                 "SNOWFLAKE": "Snowflake connection"},
         follow={"SNOWFLAKE": OFF}),       # saving it was SUPER_ADMIN only
    page("Business Rules", None, superadmin_only=True),
    page("History & Archive", None, superadmin_only=True),
    page("Table Management", "TABLE_ALTER", "EDIT", "DELETE", key="TABLE_MGMT",
         codes={"DELETE": "TABLE_DELETE"},          # same code as All Tables › Delete
         hints={"EDIT": "Add / rename / retype / drop columns, reorder columns, table settings",
                "DELETE": "Truncate a table's data / drop a table"},
         labels={"EDIT": "Alter columns", "DELETE": "Truncate / drop"}),
    page("Users", "ADMIN_USERS_READ", "CREATE", "EDIT", "DELETE", "STATUS", "FIELDS", "EXPORT",
         key="ADMIN_USERS",
         codes={"CREATE": "ADMIN_USERS_CREATE", "EDIT": "ADMIN_USERS_UPDATE",
                "DELETE": "ADMIN_USERS_DELETE"},
         hints={"EDIT": "Edit details, roles, unlock", "STATUS": "Activate / deactivate a user",
                "FIELDS": "Add / rename / hide / delete the extra user fields (Department, Designation …), "
                          "their choices and order, and rename a saved value for every user",
                "EXPORT": "Download the user list as CSV"},
         labels={"FIELDS": "Manage fields", "EXPORT": "Export CSV"},
         follow={"CREATE": OFF, "EDIT": OFF, "DELETE": OFF, "STATUS": "EDIT",
                 "FIELDS": "EDIT", "EXPORT": "EDIT"}),
    page("Roles", "ADMIN_ROLES_MANAGE", "EDIT", "STATUS",
         key="ADMIN_ROLES",
         codes={"EDIT": "ADMIN_PERMS_MANAGE"},
         hints={"VIEW": "Open the page, add / rename / delete roles",
                "EDIT": "Tick permissions for a role", "STATUS": "Activate / deactivate a role"},
         follow={"EDIT": OFF}),
    # approval sets (A, B, C …), each module's rows, every module's requests (services/approvals);
    # ADMIN and SUPER_ADMIN always — others when ticked
    page("Approvals", "ADMIN_APPROVALS", "EDIT", "EXPORT", key="APPROVALS",
         hints={"VIEW": "Open Settings › Approvals: sets, module mapping, test, requests, history",
                "EDIT": "Save approval sets and module rows, delete an unused set, re-route a waiting request",
                "EXPORT": "Download the rows, requests and history tables (CSV)"},
         labels={"EDIT": "Manage approvals", "EXPORT": "Export CSV"},
         follow={"EDIT": OFF, "EXPORT": "VIEW"}),
    page("Row-Level Security", "ADMIN_RLS_MANAGE", "CREATE", "EDIT", "DELETE", key="RLS",
         hints={"CREATE": "Add store / product scope rules for a user or role",
                "EDIT": "Save column permissions (visible / editable / masked) per role",
                "DELETE": "Remove a scope rule, an older grant or a column restriction"},
         labels={"CREATE": "Add scope", "EDIT": "Column permissions", "DELETE": "Remove scope"}),
    page("Audit Log", "ADMIN_AUDIT_READ", "EXPORT", key="AUDIT",
         hints={"EXPORT": "Download the audit log / a batch's changes as CSV"},
         labels={"EXPORT": "Export CSV"}),
    page("Daily Activity Log", None, superadmin_only=True),
    page("TempDB Maintenance", None, superadmin_only=True),
    page("Dev Sync (PROD→DEV)", None, superadmin_only=True),
    page("What's New", None),          # everybody signed in, also without the Settings module (navRegistry openToAll)
]
