"""Adhoc — pages and the actions each one checks (see app.security.access_registry)."""
from app.security.access_pages._base import OFF, page  # noqa: F401

MODULE = "MOD_ADHOC"
TITLE = "Adhoc"

PAGES = [
    page("Lookup Art Master", "LOOKUP_VIEW", "EXPORT", key="LOOKUP_ART",
         hints={"EXPORT": "Download the full lookup result as CSV"},
         labels={"EXPORT": "Download CSV"},
         scoped=("PRODUCT",)),               # master rows only for MAJ_CATs in scope
]
