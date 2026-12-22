"""
Feature notes (backend/release_notes/*.json) and what core/release_code.py reads from git (2026-12-16).

Rules: frontend/public/docs/manual/start.md › Versions.
"""
import json
import subprocess

import pytest

from app.core import release_code as rc

GOOD = {"id": "a-note", "type": "New", "module": "Reports", "title": "T", "what": "W", "example": "E", "where": "Reports › X"}


# ── the real note files ──────────────────────────────────────────────────────
def test_note_files_are_complete():
    notes, covers, problems = rc.load_notes()
    assert not problems, "\n".join(problems)
    assert len(notes) >= 90 and covers


def test_notes_fit_the_table_and_stay_short():
    """Nothing is cut when PROD records them, and a note stays readable: simple words, a few lines."""
    for n in rc.load_notes()[0]:
        assert len(n["title"]) <= 90, n["id"]
        assert len(n["what"]) <= 400 and len(n["example"]) <= 300, n["id"]
        assert len(n["module"]) <= 80 and len(n["where"]) <= 200, n["id"]
        assert len(n.get("status", "")) <= 500 and len(n.get("after", "")) <= 1000, n["id"]


def test_notes_are_english_only():
    import re
    for n in rc.load_notes()[0]:
        assert not re.search(r"[ऀ-ॿ]", json.dumps(n, ensure_ascii=False)), n["id"]


# ── what a note file must have ───────────────────────────────────────────────
@pytest.mark.parametrize("change, said", [
    ({"date": "16-12-2026"}, "date"),
    ({"covers": []}, "covers"),
    ({"notes": []}, "no_note"),
    ({"notes": [{**GOOD, "type": "Change"}]}, "type must be"),
    ({"notes": [{k: v for k, v in GOOD.items() if k != "example"}]}, "example"),
    ({"notes": [{**GOOD, "id": "Not An Id"}]}, "id may only"),
    ({"notes": [{**GOOD, "exmaple": "x"}]}, "not known"),
    ({"notes": [{**GOOD, "tables": "ARS_X"}]}, "tables"),
])
def test_a_wrong_note_file_is_named(change, said):
    bad = rc.check_file("x.json", {"date": "2026-12-16", "covers": ["feature/x"], "notes": [GOOD], **change})
    assert bad and any(said in b for b in bad), bad


def test_a_broken_file_leaves_the_others(tmp_path):
    (tmp_path / "a.json").write_text("{not json", encoding="utf-8")
    (tmp_path / "b.json").write_text(json.dumps({"date": "2026-12-16", "covers": ["feature/x"], "notes": [GOOD]}), encoding="utf-8")
    (tmp_path / "c.json").write_text(json.dumps({"date": "2026-12-17", "covers": ["feature/y"], "notes": [GOOD]}), encoding="utf-8")
    notes, covers, problems = rc.load_notes(tmp_path)
    assert [n["id"] for n in notes] == ["a-note"] and covers == {"feature/x", "feature/y"}
    assert len(problems) == 2 and "a.json" in problems[0] and "already used in b.json" in problems[1]


# ── git ──────────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("subject, branch", [
    ("Merge feature/x into main: what it does", "feature/x"),
    ("Merge fix/y: what it does", "fix/y"),
    ("Merge branch 'feature/z' into main", "feature/z"),
    ("Merge remote-tracking branch 'origin/main'", "origin/main"),
    ("Merge pull request #3 from someone/feature/p", "feature/p"),
    ("\ufeffMerge fix/bom into main", "fix/bom"),
    ("Bring fix/z up to feature/x (the common base of dev and main)", "fix/z"),
    ("Something else", ""),
])
def test_branch_of_a_merge(subject, branch):
    assert rc.branch_of(subject) == branch


@pytest.fixture()
def repo(tmp_path):
    def run(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false",
                        "-c", "core.hooksPath=/dev/null", *a], cwd=tmp_path, check=True, capture_output=True)

    def commit(file, text="x"):
        p = tmp_path / file
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        run("add", "-A")
        run("commit", "-m", f"change {file}")

    def merge(branch, file, subject=None):
        run("checkout", "-b", branch)
        commit(file, branch)
        run("checkout", "main")
        run("merge", "--no-ff", branch, "-m", subject or f"Merge {branch} into main: {file}")
        return rc.git("rev-parse", "HEAD", root=tmp_path)

    run("init", "-b", "main")
    commit("backend/app/a.py")
    tmp_path.merge_branch, tmp_path.run, tmp_path.commit_file = merge, run, commit
    return tmp_path


class _Path(type(__import__("pathlib").Path())):
    pass


@pytest.fixture()
def tmp_path(tmp_path):
    return _Path(tmp_path)          # a plain Path takes no helper functions


def test_merges_without_a_note(repo):
    first = rc.git("rev-parse", "HEAD", root=repo)
    repo.merge_branch("feature/seen", "backend/app/b.py")
    repo.merge_branch("feature/forgotten", "backend/app/c.py")
    repo.merge_branch("feature/only-docs", "docs/x.md")
    head = repo.merge_branch("feature/by-commit", "frontend/src/d.jsx")
    got = rc.merges(first, head, {"feature/seen", head[:7]}, root=repo)
    assert [(m["branch"], m["title"]) for m in got] == [("feature/forgotten", "backend/app/c.py")]


def test_state_names_the_files_changed_by_hand(repo):
    s = rc.state(root=repo)
    assert s["git"] and len(s["commit"]) == 40 and s["branch"] == "main" and s["changed_files"] == []
    (repo / "backend/app/a.py").write_text("by hand", encoding="utf-8")
    (repo / "new.txt").write_text("not in git: not listed", encoding="utf-8")
    assert rc.state(root=repo)["changed_files"] == ["backend/app/a.py"]


def test_state_without_git_follows_the_notes(tmp_path, monkeypatch):
    monkeypatch.setattr(rc, "git", lambda *a, **k: None)
    a, b = rc.state(notes=[{"id": "x"}]), rc.state(notes=[{"id": "x"}, {"id": "y"}])
    assert not a["git"] and a["commit"].startswith("notes-") and len(a["commit"]) <= 40 and a["commit"] != b["commit"]


def test_is_ancestor(repo):
    first = rc.git("rev-parse", "HEAD", root=repo)
    head = repo.merge_branch("feature/x", "backend/app/b.py")
    assert rc.is_ancestor(first, head, root=repo) and rc.is_ancestor(head, head, root=repo)
    assert not rc.is_ancestor(head, first, root=repo) and not rc.is_ancestor("0" * 40, head, root=repo)
