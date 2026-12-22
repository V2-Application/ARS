"""Get Data bulk loader: which bcp is used (2026-12-15).

From 2026-12-12 every run on prod fell back to classic insert: an old bcp (v16, from the
SQL Server 2022 install) was first on PATH, does not know -Y / -u, and only printed its
usage text. The bundled copy is now first, and a bcp too old for our options is skipped.
No database and no real bcp here: subprocess.run is replaced."""
import os
import subprocess
from types import SimpleNamespace

import pytest

from app.services import get_data_bulk as gdb

NEW_USAGE = ("usage: {p} {{dbtable | query}} {{in | out | queryout | format}} datafile\n"
             "  [-T trusted connection]   [-v version]             [-R regional enable]\n"
             "  [-d database name]        [-K application intent]  [-l login timeout]\n"
             "  [-Y[s|m|o] encrypt option][-u trust server certificate]\n")
OLD_USAGE = ("usage: {p} {{dbtable | query}} {{in | out | queryout | format}} datafile\n"
             "  [-T trusted connection]   [-v version]             [-R regional enable]\n"
             "  [-d database name]        [-K application intent]  [-l login timeout]\n")


@pytest.fixture
def server(monkeypatch, tmp_path):
    """A made-up server: .put() adds a bcp.exe with a usage text, .setup() says where
    Get Data finds them. Every start of a bcp is kept in .started."""
    monkeypatch.setattr(gdb, "_bcp_ok_cache", {})
    monkeypatch.setattr(gdb, "_too_old", [])
    usage, started = {}, []

    def put(folder, text):
        p = tmp_path / folder / "bcp.exe"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
        usage[str(p)] = text.format(p=p)
        return str(p)

    def run(cmd, **_kw):
        started.append(cmd)
        return SimpleNamespace(returncode=1, stdout=usage[cmd[0]], stderr="")

    def setup(bundled=None, on_path=None, folders=(), driver=True):
        monkeypatch.setattr(gdb, "BUNDLED_BCP", bundled or str(tmp_path / "none" / "bcp.exe"))
        monkeypatch.setattr(gdb.shutil, "which", lambda _name: on_path)
        monkeypatch.setattr(gdb, "_BCP_CANDIDATES", tuple(folders))
        monkeypatch.setattr(gdb, "_has_bcp_driver", lambda: driver)

    monkeypatch.setattr(subprocess, "run", run)
    return SimpleNamespace(put=put, setup=setup, started=started)


@pytest.mark.skipif(os.name != "nt", reason="the bundled bcp is for Windows only")
def test_the_bundled_bcp_wins_over_an_old_one_on_path(server):
    bundled = server.put("bundled", NEW_USAGE)
    server.setup(bundled=bundled, on_path=server.put("v16", OLD_USAGE))
    assert gdb.find_bcp() == bundled
    assert gdb.find_bcp() == bundled
    assert server.started == [[bundled]]          # asked once, then remembered


def test_only_an_old_bcp_means_no_bcp_and_the_reason_says_too_old(server):
    old = server.put("v16", OLD_USAGE)
    server.setup(on_path=old, folders=[old])      # the PATH one is also an install-folder one
    assert gdb.find_bcp() is None
    reason = gdb._no_bcp_reason()
    assert reason.startswith("bcp found but too old") and reason.count(old) == 1
    assert gdb.fast_path_reason([], {}) == reason  # what the run message shows


def test_a_new_bcp_on_path_is_used_when_there_is_no_bundled_one(server):
    new = server.put("v17", NEW_USAGE)
    server.setup(on_path=new)
    assert gdb.find_bcp() == new


def test_an_old_bcp_on_path_is_skipped_for_a_new_one_in_the_install_folders(server):
    old, new = server.put("v16", OLD_USAGE), server.put("v17", NEW_USAGE)
    server.setup(on_path=old, folders=[old, new])
    assert gdb.find_bcp() == new


def test_without_odbc_18_the_bundled_bcp_is_not_even_started(server):
    bundled, new = server.put("bundled", NEW_USAGE), server.put("v17", NEW_USAGE)
    server.setup(bundled=bundled, on_path=new, driver=False)
    assert gdb.find_bcp() == new
    assert server.started == [[new]]


def test_no_bcp_at_all_keeps_the_not_installed_reason(server):
    server.setup()
    assert gdb.find_bcp() is None
    assert gdb._no_bcp_reason() == "bcp is not installed on this server"


def test_a_probe_that_gets_the_usage_text_is_not_called_a_login_problem(server, monkeypatch):
    new = server.put("v17", NEW_USAGE)
    server.setup(on_path=new)
    monkeypatch.setattr(gdb, "_target_args", lambda: ["-S", "server", "-d", "db", "-Yo", "-u"])
    monkeypatch.setattr(gdb, "_mask", lambda s: s)
    ok, note = gdb._probe("windows")
    assert ok is False
    assert note.startswith("bcp rejected its options") and note.endswith("not a login problem")
    assert "queryout" in server.started[-1]       # the note came from the probe itself
