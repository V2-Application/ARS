"""
BIN2BIN ALC — the matching keys. ONE definition, used by the input builders,
the pack checks and the engine, so a bin and a requirement can never disagree
on what "the same category / size" means.

    KEY_MJ = UPPER(TRIM(MAJ_CAT))
    KEY_SZ = KEY_MJ + '|' + UPPER(TRIM(SZ)),  blank / 'NA' size → 'A'
             (VW_MASTER_PRODUCT's own rule for a size-less article)

The MAJ_CAT "[A-Z]-" prefix (B-M_TEES_HS in grid / MSA / listing, never in
alloc / hold) is NOT stripped: prefixed and unprefixed forms coexist as distinct
grid rows, and merging them double-counts (docs/obsidian Known Risks #16). The
requirement build takes its categories from the bins' own spelling, so the two
sides match by construction; a prefixed category is only flagged (PK_KEY_DRIFT).

Pure — no database. Spec: docs/BIN2BIN_ALC_BLUEPRINT.md §6.1.
"""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Optional

UNMAPPED = "#UNMAPPED"              # MAJ_CAT of an article the product master does not know
FULL_OPT = ("A", "NA")              # sizes that mark a complete option, not a size
_PREFIX = re.compile(r"^[A-Z]-(?=\S)")


def norm(x: Any) -> str:
    return "" if x is None else str(x).strip().upper()


def norm_sz(x: Any) -> str:
    s = norm(x)
    return "A" if s in ("", "NA") else s


def key_mj(maj_cat: Any) -> str:
    return norm(maj_cat)


def key_sz(maj_cat: Any, sz: Any) -> str:
    return f"{key_mj(maj_cat)}|{norm_sz(sz)}"


def has_prefix(maj_cat: Any) -> bool:
    """True for a grid-style prefixed category such as B-M_TEES_HS."""
    return bool(_PREFIX.match(norm(maj_cat)))


def clean_code(x: Any) -> str:
    """A code as it arrives from Excel or SAP: '1111090026.0' → '1111090026',
    '000001134113788006' stays (MATNR is stripped by strip_matnr), spaces gone."""
    s = "" if x is None else str(x).strip()
    if re.fullmatch(r"\d+\.0+", s):
        s = s.split(".", 1)[0]
    return s.upper()


def strip_matnr(x: Any) -> str:
    """SAP MATNR → ARS article number: leading zeros removed."""
    s = clean_code(x)
    return s.lstrip("0") or s


def parse_ts(v: Any) -> Optional[datetime]:
    """A zoned timestamp as Snowflake / a pull writes it — '2026-10-15 12:32:56.123 -0700',
    '2026-10-15T12:32:56-07:00', '…Z' — as an aware datetime. No zone → None: the
    age of LQUA data is only trusted when the stamp says which clock it is on."""
    if isinstance(v, datetime):
        return v if v.tzinfo else None
    s = str(v or "").strip()
    if not s:
        return None
    s = re.sub(r"\s*Z$", "+00:00", s)
    s = re.sub(r"\s*([+-]\d{2}):?(\d{2})$", r"\1:\2", s).replace(" ", "T", 1)
    m = re.match(r"^(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})(\.\d+)?([+-]\d{2}:\d{2})?$", s)
    if not m or not m.group(3):
        return None
    frac = (m.group(2) + "000000")[:7] if m.group(2) else ""          # '.123' → '.123000'
    try:
        return datetime.fromisoformat(m.group(1) + frac + m.group(3))
    except ValueError:
        return None
