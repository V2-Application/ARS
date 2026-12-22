"""rls_scope: a broken master view says so, instead of "being reloaded, try again".

20-Nov-2026 VW_MASTER_STORE failed with binding errors for 12 hours while every
page told users the store master was "being reloaded".
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.services import rls_scope  # noqa: E402

BINDING = ("('42000', \"[42000] [Microsoft][ODBC Driver 18 for SQL Server][SQL Server]Invalid column name "
           "'FEST_STATUS'. (207) (SQLExecDirectW); [42000] ... Could not use view or function "
           "'VW_MASTER_STORE' because of binding errors. (4413)\")")


class _Boom:
    def connect(self):
        raise RuntimeError(BINDING)


@pytest.fixture(autouse=True)
def _clean():
    rls_scope.clear_cache() if hasattr(rls_scope, "clear_cache") else None
    rls_scope._cache.clear()
    rls_scope._failed_at.clear()
    rls_scope._last_error.clear()
    yield
    rls_scope._cache.clear()
    rls_scope._failed_at.clear()
    rls_scope._last_error.clear()


def test_broken_view_message_names_the_view():
    with pytest.raises(rls_scope.MasterUnavailable) as ei:
        rls_scope.master_rows("STORE", engine=_Boom())
    msg = str(ei.value)
    assert "VW_MASTER_STORE" in msg and "broken" in msg and "being reloaded" not in msg
    # the next request inside the retry window gives the same message, without a new read
    with pytest.raises(rls_scope.MasterUnavailable) as ei2:
        rls_scope.master_rows("STORE", engine=_Boom())
    assert "VW_MASTER_STORE" in str(ei2.value)


def test_lock_timeout_still_says_reloading():
    class _Lock:
        def connect(self):
            raise RuntimeError("Lock request time out period exceeded. (1222)")
    with pytest.raises(rls_scope.MasterUnavailable) as ei:
        rls_scope.master_rows("STORE", engine=_Lock())
    assert "being reloaded" in str(ei.value)


def test_held_list_is_still_used_when_the_view_breaks():
    rls_scope.set_master_rows("STORE", [{"ST_CD": "HB05"}])
    rls_scope._cache["STORE"] = (0.0, [{"ST_CD": "HB05"}])      # stale → reload is tried
    assert rls_scope.master_rows("STORE", engine=_Boom()) == [{"ST_CD": "HB05"}]
