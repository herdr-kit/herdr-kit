# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import dataclasses
import json
import os
import stat
import time

from datetime import datetime, timezone

import pytest
from fakes.approver import FakeApprover

from herdr_kit import approval, config


def _order(**kw):
    base = dict(to="agent-a", body="ship it", created_at="2026-10-25T10:00:00Z", nonce="n1")
    base.update(kw)
    return approval.Order(**base)


def _approved(ap, order):
    h = ap.request(order)
    assert ap.poll(h) == "pending"
    got = ap.poll(h)
    assert isinstance(got, approval.Approval)
    return got


def test_digest_is_stable_and_binds_every_field():
    a = _order()
    assert a.digest() == _order().digest()
    for field, val in (("to", "agent-b"), ("body", "other"), ("created_at", "2026-10-25T10:00:01Z"), ("nonce", "n2")):
        assert dataclasses.replace(a, **{field: val}).digest() != a.digest()
    assert len(a.digest()) == 64


def test_new_order_has_nonce_and_utc_time():
    o = approval.new_order("agent-a", "x")
    assert len(o.nonce) == 32 and o.created_at.endswith("Z")


def test_fake_round_trip_request_poll_verify(home):
    ap, o = FakeApprover(), _order()
    got = _approved(ap, o)
    assert ap.verify(o, got) == approval.Claims(jti=got.jti, approved_at=got.approved_at)
    assert approval.check(ap, o, got, approval.JtiStore()) is None


def test_approval_for_order_a_does_not_verify_order_b(home):
    ap = FakeApprover()
    got = _approved(ap, _order())
    other = _order(body="something else")
    assert isinstance(ap.verify(other, got), str)
    assert approval.check(ap, other, got, approval.JtiStore()) is not None


def test_jti_used_once(home):
    ap, o, store = FakeApprover(), _order(), approval.JtiStore()
    got = _approved(ap, o)
    assert approval.check(ap, o, got, store) is None
    assert approval.check(ap, o, got, store) == "approval already used"


def test_invalid_approval_does_not_burn_jti(home):
    ap, o, store = FakeApprover(), _order(), approval.JtiStore()
    good = _approved(ap, o)
    bad = dataclasses.replace(good, token="0" * 64)
    assert approval.check(ap, o, bad, store) is not None
    assert approval.check(ap, o, good, store) is None


def test_unparsable_approved_at_does_not_burn_jti(home):
    o, store = _order(), approval.JtiStore()
    ap = FakeApprover(approved_at="yesterday-ish")      # signed into the token, so verify passes
    bad = _approved(ap, o)
    assert approval.check(ap, o, bad, store) == "bad approved_at"
    good = _approved(FakeApprover(), o)
    assert approval.check(ap, o, good, store) is None


def test_jti_store_is_0600_and_prunes(home):
    store = approval.JtiStore()
    now = time.time()
    assert store.use("old", now - 3 * 86400) is True
    assert store.use("fresh", now + 3600) is True
    assert store.use("fresh", now + 3600) is False
    path = config.state_dir() / "approval" / "jti.json"
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(path.parent).st_mode) == 0o700
    assert set(json.loads(path.read_text())) == {"fresh"}
    assert store.use("old", now - 3 * 86400) is True   # pruned, so it can be used again


@pytest.mark.parametrize("junk", ["{not json", "[1, 2]", ""])
def test_corrupt_store_refuses_and_is_left_alone(home, junk):
    ap, o = FakeApprover(), _order()
    got = _approved(ap, o)
    path = config.state_dir() / "approval" / "jti.json"
    path.parent.mkdir(parents=True)
    path.write_text(junk)
    assert approval.check(ap, o, got, approval.JtiStore()) == "jti store unreadable"
    assert path.read_text() == junk


def test_relabelled_jti_is_refused(home):
    ap, o, store = FakeApprover(), _order(), approval.JtiStore()
    got = _approved(ap, o)
    assert approval.check(ap, o, got, store) is None
    relabelled = dataclasses.replace(got, jti="another-id")
    assert approval.check(ap, o, relabelled, store) == "approval fields do not match the token"
    assert approval.check(ap, o, got, store) == "approval already used"


def test_approved_at_moved_to_the_future_is_refused(home):
    now = time.time()
    ap, o, store = FakeApprover(approved_at=_at(now - 2 * 86400)), _order(), approval.JtiStore()
    got = _approved(ap, o)
    moved = dataclasses.replace(got, approved_at=_at(now - 10))
    assert approval.check(ap, o, moved, store, now=now) == "approval fields do not match the token"
    assert approval.check(ap, o, got, store, now=now) == "approval expired"


def test_unknown_backend_names_known_ones(monkeypatch):
    monkeypatch.setitem(approval.BACKENDS, "alpha", lambda settings: FakeApprover())
    with pytest.raises(KeyError) as e:
        approval.backend("nope", {})
    assert "alpha" in str(e.value)
    assert isinstance(approval.backend("alpha", {}), FakeApprover)


def _at(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def test_expired_approval_is_refused_and_does_not_burn_jti(home):
    now = time.time()
    o, store = _order(), approval.JtiStore()
    ap = FakeApprover(approved_at=_at(now - 86400 - 60))
    got = _approved(ap, o)
    assert approval.check(ap, o, got, store, now=now) == "approval expired"
    assert approval.check(ap, o, got, store, now=now - 3600) is None   # jti was not burned


def test_future_approval_is_refused(home):
    now = time.time()
    o, store = _order(), approval.JtiStore()
    ap = FakeApprover(approved_at=_at(now + 600))
    got = _approved(ap, o)
    assert approval.check(ap, o, got, store, now=now) == "approval from the future"
    ap2 = FakeApprover(approved_at=_at(now + 60))      # within the clock skew
    assert approval.check(ap2, o, _approved(ap2, o), store, now=now) is None


def test_fresh_approval_passes(home):
    now = time.time()
    ap, o = FakeApprover(approved_at=_at(now - 10)), _order()
    assert approval.check(ap, o, _approved(ap, o), approval.JtiStore(), now=now) is None


def test_lone_surrogate_is_rejected_cleanly():
    with pytest.raises(ValueError, match="not valid UTF-8"):
        approval.new_order("agent-a", "bad \ud800 text")
    with pytest.raises(ValueError, match="not valid UTF-8"):
        _order(body="\udc80").digest()


def test_failed_write_removes_temp_file(home, monkeypatch):
    store = approval.JtiStore()
    assert store.use("a", time.time() + 100) is True

    def boom(src, dst):
        raise OSError("disk full")
    monkeypatch.setattr(approval.os, "replace", boom)
    with pytest.raises(OSError):
        store.use("b", time.time() + 100)
    assert sorted(p.name for p in store.path.parent.iterdir()) == ["jti.json", "jti.lock"]


def _race(start, out):
    start.wait()
    out.put(approval.JtiStore().use("same", time.time() + 1000))


def test_concurrent_use_of_one_jti_succeeds_once(home):
    import multiprocessing
    ctx = multiprocessing.get_context("fork")
    start, out = ctx.Event(), ctx.Queue()
    procs = [ctx.Process(target=_race, args=(start, out)) for _ in range(4)]
    for p in procs:
        p.start()
    start.set()
    results = [out.get(timeout=30) for _ in procs]
    for p in procs:
        p.join(30)
    assert sorted(results) == [False, False, False, True]


class _Numeric(FakeApprover):
    """A backend whose verified claims carry a `jti` that is not a string."""

    def __init__(self, jti):
        super().__init__()
        self._jti = jti

    def verify(self, order, approval_):
        return approval.Claims(jti=self._jti, approved_at=approval_.approved_at)


class _SpyStore:
    def use(self, jti, exp):
        raise AssertionError("the store must not be touched for a bad jti")


@pytest.mark.parametrize("jti", [1, 1.5, None, ["a"], {"a": 1}, True])
def test_jti_that_is_not_a_string_is_refused_before_the_store(jti):
    ap, o = _Numeric(jti), _order()
    got = approval.Approval(token="t", jti=jti, approved_at="2026-10-25T10:00:00Z", backend="fake")
    assert approval.check(ap, o, got, _SpyStore(), now=1792922700.0) == "jti must be a string"


def test_string_one_then_numeric_one_cannot_replay(home):
    # JtiStore prunes by the real clock, so `at` follows it: a fixed date makes the test fail a day after its expiry
    now = datetime.now(timezone.utc).timestamp()
    o, store = _order(), approval.JtiStore()
    at = datetime.fromtimestamp(now - 300, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")      # five minutes ago
    s = approval.Approval(token="t", jti="1", approved_at=at, backend="fake")
    assert approval.check(_Numeric("1"), o, s, store, now=now) is None
    n = approval.Approval(token="t", jti=1, approved_at=at, backend="fake")
    assert approval.check(_Numeric(1), o, n, store, now=now) == "jti must be a string"
    assert approval.check(_Numeric("1"), o, s, store, now=now) == "approval already used"


def test_the_token_is_not_in_a_repr():
    a = approval.Approval(token="SECRET-TOKEN", jti="j", approved_at="2026-10-25T10:00:00Z", backend="fake")
    assert "SECRET-TOKEN" not in repr(a) and "SECRET-TOKEN" not in str(a)


def test_store_directory_that_is_a_file_refuses_cleanly(home):
    ap, o = FakeApprover(), _order()
    got = _approved(ap, o)
    blocker = config.state_dir() / "approval"
    blocker.parent.mkdir(parents=True, exist_ok=True)
    blocker.write_text("not a directory")
    assert approval.check(ap, o, got, approval.JtiStore()) == "jti store unreadable"
    assert blocker.read_text() == "not a directory"
