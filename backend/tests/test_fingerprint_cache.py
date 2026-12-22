"""FingerprintCache: work out once, serve until the tables change; concurrent
requests for the same key share one calculation (Listing summary cache)."""
import threading
import time

import pytest

from app.services.fingerprint_cache import FingerprintCache


class Counter:
    def __init__(self, value="v", delay=0.0):
        self.n, self.value, self.delay = 0, value, delay

    def __call__(self):
        self.n += 1
        if self.delay:
            time.sleep(self.delay)
        return f"{self.value}{self.n}"


def test_same_fingerprint_serves_saved_answer():
    c = FingerprintCache("t", min_age_s=0)
    compute = Counter()
    assert c.get("k", lambda: 1, compute) == "v1"
    assert c.get("k", lambda: 1, compute) == "v1"
    assert compute.n == 1 and c.stats["same_fp"] == 1


def test_changed_fingerprint_recounts():
    c = FingerprintCache("t", min_age_s=0)
    compute, fp = Counter(), [1]
    c.get("k", lambda: fp[0], compute)
    fp[0] = 2
    assert c.get("k", lambda: fp[0], compute) == "v2"


def test_fresh_answer_skips_even_the_fingerprint():
    c = FingerprintCache("t", min_age_s=60)
    reads = []
    c.get("k", lambda: reads.append(1) or 1, Counter())
    c.get("k", lambda: reads.append(1) or 1, Counter())
    assert len(reads) == 1 and c.stats["fresh"] == 1


def test_max_age_recounts_even_with_same_fingerprint():
    c = FingerprintCache("t", min_age_s=0, max_age_s=0.05)
    compute = Counter()
    c.get("k", lambda: 1, compute)
    time.sleep(0.08)
    assert c.get("k", lambda: 1, compute) == "v2"


def test_unreadable_fingerprint_never_caches():
    c = FingerprintCache("t", min_age_s=0)
    compute = Counter()

    def boom():
        raise RuntimeError("no VIEW SERVER STATE")
    assert c.get("k", boom, compute) == "v1"
    assert c.get("k", boom, compute) == "v2"


def test_scopes_have_their_own_answers():
    c = FingerprintCache("t", min_age_s=0)
    assert c.get(("all",), lambda: 1, Counter("all")) == "all1"
    assert c.get((frozenset({"HB05"}), None), lambda: 1, Counter("hb")) == "hb1"
    assert c.get(("all",), lambda: 1, Counter("x")) == "all1"


def test_concurrent_opens_share_one_calculation():
    c = FingerprintCache("t", min_age_s=0)
    compute = Counter(delay=0.3)
    out = []
    threads = [threading.Thread(target=lambda: out.append(c.get("k", lambda: 1, compute)))
               for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert compute.n == 1
    assert out == ["v1"] * 5
    assert c.stats["joined"] == 4


def test_waiters_get_the_leaders_error_and_next_call_retries():
    c = FingerprintCache("t", min_age_s=0)
    calls = []

    def failing():
        calls.append(1)
        time.sleep(0.2)
        raise ValueError("deadlock 1205")
    errors = []

    def call():
        try:
            c.get("k", lambda: 1, failing)
        except ValueError as e:
            errors.append(str(e))
    threads = [threading.Thread(target=call) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(5)
    assert len(calls) == 1 and errors == ["deadlock 1205"] * 3
    assert c.get("k", lambda: 1, Counter()) == "v1"   # nothing cached from the failure


def test_oldest_scope_dropped_past_max_entries():
    c = FingerprintCache("t", min_age_s=0, max_entries=2)
    for k in ("a", "b", "c"):
        c.get(k, lambda: 1, Counter(k))
        time.sleep(0.01)
    assert set(c._entries) == {"b", "c"}


@pytest.mark.parametrize("rule_on, computes", [(False, 2), (True, 1)])
def test_listing_summary_endpoint_uses_cache_only_when_rule_on(monkeypatch, rule_on, computes):
    from app.api.v1.endpoints import listing as L
    from app.services.rls_scope import UNLIMITED
    monkeypatch.setattr(L, "rule_flag", lambda key, default=True: rule_on if key == "PERF_LISTING_SUMMARY_CACHE" else default)
    monkeypatch.setattr(L, "_summary_cache", FingerprintCache("listing_summary"))
    monkeypatch.setattr(L, "table_fingerprint", lambda conn, t, v: ("fp",))

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def exec_driver_sql(self, sql): pass

    class Engine:
        def connect(self): return Conn()
    monkeypatch.setattr(L, "get_data_engine", lambda: Engine())
    monkeypatch.setattr(L, "_table_exists", lambda conn, t: True)
    n = []
    monkeypatch.setattr(L, "_compute_listing_summary", lambda conn, rls: n.append(1) or {"success": True, "data": {"x": len(n)}})
    a = L.listing_summary(current_user=None, rls=UNLIMITED)
    b = L.listing_summary(current_user=None, rls=UNLIMITED)
    assert len(n) == computes
    assert a["data"]["x"] == 1 and b["data"]["x"] == computes
