"""
Login 500 of 2026-11-18 on a REAL SQL Server: "UPDATE statement on table 'rbac_users' expected to
update 1 row(s); -1 were matched" (StaleDataError).

Cause: user_fields.ensure_schema runs two batches at every start that begin with SET NOCOUNT ON.
SET NOCOUNT stays on the pooled connection after the batch, so the next user of that connection
(the login's UPDATE of failed_attempts / last_login) gets row count -1 and the ORM refuses it.

Opt-in: set ARS_TEST_MSSQL to an ODBC connection string of a scratch/dev instance (never prod), e.g.

    set ARS_TEST_MSSQL=DRIVER={ODBC Driver 17 for SQL Server};SERVER=localhost\\SQLEXPRESS;DATABASE=tempdb;Trusted_Connection=yes;TrustServerCertificate=yes
    python -m pytest tests/test_user_fields_nocount_sqlserver.py -v

One pooled connection (pool_size=1) so the start-up batches and the next caller share it, as in
the server. Only a session temp table (#...) is created — nothing persists. dbo.rbac_users does
not exist in tempdb, so the second batch fails: that checks the error path too.
"""
from __future__ import annotations

import os
import sys
import urllib.parse

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sqlalchemy import Column, Integer, MetaData, Table, create_engine, text  # noqa: E402
from sqlalchemy.exc import DBAPIError  # noqa: E402
from sqlalchemy.orm import Session, registry  # noqa: E402
from sqlalchemy.pool import QueuePool  # noqa: E402

from app.services import user_fields as uf  # noqa: E402

DSN = os.getenv("ARS_TEST_MSSQL")
pyodbc = pytest.importorskip("pyodbc")
pytestmark = pytest.mark.skipif(not DSN, reason="ARS_TEST_MSSQL not set")


@pytest.fixture
def eng():
    e = create_engine("mssql+pyodbc:///?odbc_connect=" + urllib.parse.quote_plus(DSN),
                      poolclass=QueuePool, pool_size=1, max_overflow=0)
    yield e
    e.dispose()


def _nocount_on(conn) -> bool:
    return bool(conn.execute(text("SELECT @@OPTIONS & 512")).scalar())


def test_start_up_batches_leave_nocount_off(eng):
    uf.ensure_schema(eng)
    with eng.connect() as conn:
        assert not _nocount_on(conn)


def test_batch_that_fails_still_sets_nocount_back(eng):
    with pytest.raises(DBAPIError, match="Divide by zero"):
        uf._run_batch(eng, "SET NOCOUNT ON; SELECT 1 / 0;")
    with eng.connect() as conn:
        assert not _nocount_on(conn)


def test_orm_update_after_start_up_is_not_stale(eng):
    """The login's own step: an ORM UPDATE of one row right after start-up."""
    md = MetaData()
    users = Table("#u", md, Column("id", Integer, primary_key=True, autoincrement=False),
                  Column("failed_attempts", Integer))

    class U:
        pass

    registry().map_imperatively(U, users)
    with eng.begin() as conn:                                # the pooled connection keeps #u
        conn.execute(text("CREATE TABLE [#u] (id INT PRIMARY KEY, failed_attempts INT)"))
        conn.execute(text("INSERT INTO [#u] VALUES (1, 3)"))
    uf.ensure_schema(eng)
    with Session(eng) as s:
        u = s.get(U, 1)
        u.failed_attempts = 0
        s.commit()                                           # StaleDataError before the fix
        assert s.get(U, 1).failed_attempts == 0
