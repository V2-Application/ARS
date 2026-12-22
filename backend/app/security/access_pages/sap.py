"""SAP — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_SAP"
TITLE = "SAP"

# Every SAP write / live read was the ADMIN role only (sap.py still lets ADMIN in, and the
# connection save stays SUPER_ADMIN unless ticked), so no action goes to page viewers.
PAGES = [
    page("Data Pulls", "PAGE_SAP_PULLS", "CREATE", "EDIT", "DELETE", "STATUS", "RUN",
         hints={"CREATE": "Add a pull definition",
                "EDIT": "Change a pull (source, fields, filter, target, schedule)",
                "DELETE": "Remove a pull",
                "STATUS": "Enable / disable a pull",
                "RUN": "Run a pull now"},
         labels={"CREATE": "New pull", "STATUS": "Enable / disable", "RUN": "Run now"},
         follow={"CREATE": OFF, "EDIT": OFF, "DELETE": OFF, "STATUS": OFF, "RUN": OFF}),
    page("SAP Explorer", "PAGE_SAP_EXPLORER", "RUN",
         hints={"RUN": "Read live rows from SAP / OData / Snowflake, search tables / fields and list OData services"},
         labels={"RUN": "Read live data"},
         follow={"RUN": OFF}),
    page("Run History", "PAGE_SAP_RUNS"),
    page("Connection", "PAGE_SAP_CONNECTION", "EDIT",
         hints={"EDIT": "Save the gateway URL, API key and Snowflake door (testing the connection "
                        "also stays open to the ADMIN role)"},
         labels={"EDIT": "Save / test connection"},
         follow={"EDIT": OFF}),
]
