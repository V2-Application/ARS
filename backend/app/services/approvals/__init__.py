"""
Approvals — one engine for every module that needs an approval (docs/obsidian/Approver Mechanism.md).

Three building blocks, edited on Settings › Approvals:
  · APPROVAL SETS (A, B, C …, store.py): a ladder of levels 1 … top, each naming employees by
    mobile (rbac_users.mobile_no is unique, names repeat); a person sits in one level of a set
    and may be in several sets.
  · ENGINES (engines/): how a set approves — Any one above (one approval from anyone at a level
    above the maker's own), Step by step (L1, then L2 …), All approve (every level, any order),
    No approval (written at submit, logged).
  · MODULE MAPPING (ARS_APPROVAL_FLOW, flow.py): per module, rows "when → set + engine + from
    level"; the first matching row from the top decides; a module's last active row is its
    'Any change' row.

What every engine shares (the approver mechanism): ADMIN / SUPER_ADMIN approve anything and
their own change is written at submit; the maker never approves; a maker's own level and those
below it are skipped, and the top person of the set writes their own change at once (the admins
are told); each approver approves the part their data scope holds; return / reject by any one
sends the whole request back; a request keeps the set, engine and approvers it was sent with
(an admin may re-route a waiting one to today's settings).

A MODULE plugs in through a connector (connector.py, connectors/): its name, rights, the
conditions and scopes its rows offer, its people checks (right, data scope, part) and its
requests / bell items. CONT% Plan is the first (connectors/cont_plan.py); its requests,
mails and review link stay in services/cont_plan*.py.
"""
