"""
What code is running here, and which feature notes it brings (2026-12-16). No database in this file.

  state()        commit, its time, branch and the files changed by hand in this folder
  load_notes()   the feature notes: backend/release_notes/*.json, one file per branch
  merges()       the merges into main between two commits and whether a note covers each of them

A note file (tests/test_release_notes.py checks every one of them):

  {"date": "2026-12-16",
   "covers": ["fix/bdc-do-received"],           branch names, or the short commit of a merge
   "no_note": "why users see nothing of it",    only when "notes" is empty
   "guide": "no guide change needed: why",      only when a changed page's guide chapter stays as it is
   "notes": [{"id": "bdc-do-right-store",       never changed once it is merged
              "type": "Fixed",                  New | Better | Fixed
              "module": "Pending Allocation",
              "title": "...", "what": "...", "example": "...", "where": "...",
              "status": "Off until ...",        optional
              "after": "...",                   optional: what has to be done once after the deploy
              "tables": ["ARS_X"],              optional: tables it needs, checked when the version is made
              "date": "2026-12-15"}]}           optional: its own day, when it differs from the file's

Rules: frontend/public/docs/manual/start.md › Versions.
"""
import hashlib
import json
import os
import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from app.core.ist_time import IST

BACKEND = Path(__file__).resolve().parents[2]
ROOT = BACKEND.parent
NOTES_DIR = BACKEND / "release_notes"
TYPES = ("New", "Better", "Fixed")
REQUIRED = ("id", "type", "module", "title", "what", "example", "where")
OPTIONAL = ("status", "after", "tables", "date")
# the notes in What's New end on this day: the first version looks at every merge after it
FIRST_DAY = "2026-07-25"
_SEP = "\x1f"


def git(*args: str, root: Optional[Path] = None, timeout: int = 30) -> Optional[str]:
    """git's answer, or None when there is no git, no repository or an error. Never writes, never asks anything."""
    try:
        # safe.directory: the prod folder may belong to another Windows user than the one who starts ARS
        out = subprocess.run(["git", "-c", "safe.directory=*", "-c", "core.quotepath=off", *args],
                             cwd=str(root or ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace",
                             timeout=timeout, env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"})
        return out.stdout.strip("\n") if out.returncode == 0 else None
    except Exception:
        return None


def _ist(iso: Optional[str]) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(IST).replace(tzinfo=None)
    except Exception:
        return None


def state(root: Optional[Path] = None, notes: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """The code in this folder. Without git (a copied folder) the set of note ids stands in for the commit."""
    head = git("log", "-1", "--format=%H%x1f%cI", root=root)
    if head:
        commit, at = head.split(_SEP)
        changed = git("status", "--porcelain", "--untracked-files=no", root=root) or ""
        return {"commit": commit, "commit_at": _ist(at), "git": True,
                "branch": git("rev-parse", "--abbrev-ref", "HEAD", root=root) or "unknown",
                "changed_files": [ln[3:].strip('"') for ln in changed.splitlines() if len(ln) > 3]}
    ids = ",".join(sorted(n["id"] for n in (notes if notes is not None else load_notes()[0])))
    return {"commit": "notes-" + hashlib.sha1(ids.encode()).hexdigest()[:30], "commit_at": None, "git": False,
            "branch": os.environ.get("ARS_BRANCH") or "unknown", "changed_files": []}


def is_ancestor(old: str, new: str, root: Optional[Path] = None) -> bool:
    """`old` is part of `new`'s history (or the same commit). Unknown commits = False."""
    return bool(old and new) and git("merge-base", "--is-ancestor", old, new, root=root) is not None


# ── feature notes ────────────────────────────────────────────────────────────
def check_file(name: str, d: Any) -> List[str]:
    """What is wrong with one note file, in words. Empty = fine."""
    if not isinstance(d, dict):
        return [f"{name}: not a JSON object"]
    bad = []
    try:
        datetime.strptime(str(d.get("date")), "%Y-%m-%d")
    except ValueError:
        bad.append(f"{name}: \"date\" must look like 2026-12-31")
    covers, notes = d.get("covers"), d.get("notes")
    if not isinstance(covers, list) or not covers or not all(isinstance(c, str) and c.strip() for c in covers):
        bad.append(f"{name}: \"covers\" must name the branch (or merge commit) the notes are about")
    if not isinstance(notes, list):
        return bad + [f"{name}: \"notes\" must be a list"]
    if not notes and not str(d.get("no_note") or "").strip():
        bad.append(f"{name}: no notes, so \"no_note\" must say why users see nothing of it")
    for i, n in enumerate(notes, 1):
        where = f"{name} note {i}"
        if not isinstance(n, dict):
            bad.append(f"{where}: not an object")
            continue
        bad += [f"{where}: \"{k}\" is missing" for k in REQUIRED if not str(n.get(k) or "").strip()]
        bad += [f"{where}: \"{k}\" is not known" for k in n if k not in REQUIRED + OPTIONAL]
        if n.get("type") and n["type"] not in TYPES:
            bad.append(f"{where}: type must be one of {', '.join(TYPES)}")
        if n.get("id") and not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,79}", str(n["id"])):
            bad.append(f"{where}: id may only use small letters, digits and - (3 to 80)")
        if n.get("date") and not re.fullmatch(r"\d{4}-\d\d-\d\d", str(n["date"])):
            bad.append(f"{where}: date must look like 2026-12-31")
        t = n.get("tables", [])
        if not isinstance(t, list) or not all(isinstance(x, str) and re.fullmatch(r"\w+", x) for x in t):
            bad.append(f"{where}: \"tables\" must be a list of table names")
    return bad


def load_notes(folder: Optional[Path] = None) -> Tuple[List[Dict[str, Any]], Set[str], List[str]]:
    """(notes oldest file first, what they cover, problems). A broken file is reported and left out; the rest counts."""
    notes: List[Dict[str, Any]] = []
    covers: Set[str] = set()
    problems: List[str] = []
    seen: Dict[str, str] = {}
    for f in sorted((folder or NOTES_DIR).glob("*.json")):
        try:
            d = json.loads(f.read_text(encoding="utf-8-sig"))
        except Exception as e:
            problems.append(f"{f.name}: cannot be read ({e})")
            continue
        bad = check_file(f.name, d)
        if bad:
            problems += bad
            continue
        covers |= {c.strip() for c in d["covers"]}
        for n in d["notes"]:
            if n["id"] in seen:
                problems.append(f"{f.name}: id {n['id']} is already used in {seen[n['id']]}")
                continue
            seen[n["id"]] = f.name
            notes.append({"date": d["date"], **n, "file": f.name})
    return notes, covers, problems


# ── merges without a note ────────────────────────────────────────────────────
# "Merge feature/x into main: …", "Merge feature/x: …", "Merge branch 'x' into main", "Merge pull request #3 from u/x",
# "Bring feature/x up to …"
_MERGE = re.compile(r"^\ufeff?(?:Merge|Bring) (?:pull request #\d+ from [^/\s]+/|(?:remote-tracking )?branch )?'?([\w./+-]+?)'?(?=[\s:(]|$)")
_PLUMBING = {"main", "dev", "master", "HEAD"}
# a merge that touches nothing else changes nothing in the application
_QUIET = re.compile(r"^(docs/|tools/|\.claude/|\.github/|backend/tests/|backend/app/docs/|backend/release_notes/|"
                    r"frontend/public/docs/|frontend/src/guide/)|\.md$|\.docx$", re.I)


def branch_of(subject: str) -> str:
    m = _MERGE.match(subject or "")
    return m.group(1) if m else ""


def merges(since: Optional[str], until: str, covers: Set[str], root: Optional[Path] = None) -> List[Dict[str, Any]]:
    """The merges on the main line after commit `since` (None = after FIRST_DAY) up to `until`, newest first, that
    changed the application and are covered by no note: [{commit, at, branch, title}]."""
    span = [f"{since}..{until}"] if since else [f"--since={FIRST_DAY} 00:00", until]
    out = git("log", "--first-parent", "--merges", "-m", "--name-only", "--format=%x1e%h%x1f%cI%x1f%s", *span,
              root=root, timeout=60)
    found = []
    for block in (out or "").split("\x1e")[1:]:
        head, _, files = block.partition("\n")
        commit, at, subject = head.split(_SEP, 2)
        branch = branch_of(subject)
        short = branch[len("origin/"):] if branch.startswith("origin/") else branch
        known = any(c == short or (re.fullmatch(r"[0-9a-f]{7,40}", c) and (c.startswith(commit) or commit.startswith(c)))
                    for c in covers)
        touched = [x for x in files.splitlines() if x.strip()]
        if known or not any(not _QUIET.search(x) for x in touched):
            continue
        title = re.sub(r"^\ufeff?Merge .*? into [\w./-]+\s*:?\s*", "", subject) or subject
        found.append({"commit": commit, "at": _ist(at), "branch": "" if short in _PLUMBING else short, "title": title[:300]})
    return found
