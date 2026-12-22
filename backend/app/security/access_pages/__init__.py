"""One file per sidebar father menu (MODULE, TITLE, PAGES), in sidebar order (ORDER).

A page = page(label, view_code, *actions, codes=..., hints=..., follow=..., key=...):
  * label / order match the item in frontend/src/components/layout/navRegistry.js;
  * actions: CREATE EDIT DELETE STATUS (the Add / Edit / Delete / Active-Inactive
    columns) and RUN APPROVE UPLOAD EXPORT (or a page-specific name) - only what
    the page really checks, on its API (RequireAccess) and its buttons (can());
  * codes: keep an existing permission code for an action; else `<id>.<ACTION>`;
  * follow: who gets a brand-new code once at startup - default "VIEW" (everyone
    who can open the page keeps what they could do), OFF = super admin only;
  * key: the page id RequireAccess / can() use (default: its view code) - needed
    when two pages share a view code.
"""
from app.security.access_pages import (
    data_mgmt, master, listing_alloc, grt_alc, sz1_alc, bin2bin_alc,
    adhoc, reports, get_data, sap, fa_cons, pend_alc, data_validation, settings,
)

ORDER = [data_mgmt, master, listing_alloc, grt_alc, sz1_alc, bin2bin_alc,
         adhoc, reports, get_data, sap, fa_cons, pend_alc, data_validation, settings]
