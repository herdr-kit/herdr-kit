# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import subprocess
import threading

from herdr_kit.ciview import ghcache

RAW = [
    {"name": "bats (shard 1)", "status": "completed", "conclusion": "success", "started_at": "2026-11-07T10:00:00Z",
     "completed_at": "2026-11-07T10:03:10Z", "html_url": "https://example.test/job/1"},
    {"name": "unit", "status": "in_progress", "conclusion": None, "started_at": "2026-11-07T10:00:00Z", "completed_at": None,
     "html_url": "https://example.test/job/2"},
]


def http(code, headers=None, body=""):
    return "".join([f"HTTP/2.0 {code} X\r\n"] + [f"{k}: {v}\r\n" for k, v in (headers or {}).items()] + ["\r\n", body])


class FakeGh:
    """A fake `gh`: a server with one ETag, a remaining count, a call log; a request with the current ETag gets 304 (exit 1)."""

    def __init__(self, remaining=4000, etag='W/"e1"', fail_status=None):
        self.remaining, self.etag, self.fail_status = remaining, etag, fail_status
        self.calls, self.lock = [], threading.Lock()

    def __call__(self, argv, **kw):
        with self.lock:
            self.calls.append(argv)
            if argv[1:3] == ["api", "rate_limit"]:
                return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": {"core": {"remaining": self.remaining}}}), "")
            inm = argv[argv.index("-H") + 1].split(": ", 1)[1] if "-H" in argv else None
            hdr = {"Etag": self.etag, "X-Ratelimit-Remaining": str(self.remaining)}
            if self.fail_status:
                return subprocess.CompletedProcess(argv, 1, http(self.fail_status, hdr), "gh: HTTP error")
            if inm == self.etag:
                return subprocess.CompletedProcess(argv, 1, http(304, hdr), "gh: HTTP 304")
            if "/actions/workflows?" in " ".join(argv):
                return subprocess.CompletedProcess(argv, 0, http(200, hdr, json.dumps({"workflows": [{"id": 1, "state": "active"}]})), "")
            if "branch=main" in " ".join(argv):
                runs = {"workflow_runs": [{"workflow_id": 1, "head_sha": "abc1234", "conclusion": "failure", "updated_at": "2026-11-07T09:50:00Z",
                                           "html_url": "https://example.test/run/9", "event": "push"}]}
                return subprocess.CompletedProcess(argv, 0, http(200, hdr, json.dumps(runs)), "")
            return subprocess.CompletedProcess(argv, 0, http(200, hdr, json.dumps({"jobs": RAW})), "")

    def api_calls(self):
        return [c for c in self.calls if c[2] != "rate_limit"]


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def cache(tmp_path, gh, clock, **kw):
    return ghcache.GhCache(tmp_path / "gh-cache.json", run=gh, clock=clock, gh="gh", **kw)


def test_200_stores_etag_and_remaining_and_converts_jobs(tmp_path):
    gh, clock = FakeGh(), Clock()
    r = cache(tmp_path, gh, clock).get_jobs("o/r", 7)
    assert r.status == "fetched" and [j.name for j in r.jobs] == ["bats (shard 1)", "unit"]
    assert (r.jobs[0].group, r.jobs[0].state, r.jobs[0].seconds, r.jobs[0].url) == ("bats", "success", 190, "https://example.test/job/1")
    assert (r.jobs[1].group, r.jobs[1].state, r.jobs[1].seconds) == ("", "in_progress", 0)
    saved = json.loads((tmp_path / "gh-cache.json").read_text())
    assert saved["remaining"] == 4000 and saved["entries"]["repos/o/r/actions/runs/7/jobs?per_page=100"]["etag"] == 'W/"e1"'


def test_fresh_entry_makes_no_call(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    n = len(gh.calls)
    clock.t += 59
    r = c.get_jobs("o/r", 7)
    assert r.status == "fresh" and r.age_seconds == 59 and len(gh.calls) == n


def test_ttl_floor_is_60(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock, ttl=5)
    assert c.ttl == 60
    c.get_jobs("o/r", 7)
    clock.t += 30
    assert c.get_jobs("o/r", 7).status == "fresh"


def test_stale_entry_sends_if_none_match_and_304_renews(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    clock.t += 61
    r = c.get_jobs("o/r", 7)
    assert r.status == "revalidated" and r.age_seconds == 0 and len(r.jobs) == 2
    last = gh.api_calls()[-1]
    assert last[last.index("-H") + 1] == 'If-None-Match: W/"e1"'
    clock.t += 30
    assert c.get_jobs("o/r", 7).status == "fresh"       # the 304 renewed the entry


def test_changed_run_is_fetched_again(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    gh.etag = 'W/"e2"'
    clock.t += 61
    assert c.get_jobs("o/r", 7).status == "fetched"


def test_below_min_remaining_makes_no_call_and_warns(tmp_path):
    gh, clock = FakeGh(remaining=999), Clock()
    r = cache(tmp_path, gh, clock).get_jobs("o/r", 7)
    assert r.status == "blocked_low_remaining" and "999" in r.warning and gh.api_calls() == []


def test_low_remaining_serves_the_cache_marked_old(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    gh.remaining = 500
    clock.t += 61
    c.get_jobs("o/r", 7)                                 # 304 header carries remaining=500
    clock.t += 61
    r = c.get_jobs("o/r", 7)
    assert r.status == "blocked_low_remaining" and len(r.jobs) == 2 and r.age_seconds == 61


def test_unknown_remaining_checks_rate_limit_first(tmp_path):
    gh, clock = FakeGh(), Clock()
    cache(tmp_path, gh, clock).get_jobs("o/r", 7)
    assert gh.calls[0][1:3] == ["api", "rate_limit"] and gh.calls[1][3].startswith("repos/")


def test_hourly_ceiling_blocks_and_expires(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock, max_per_hour=2)
    for run_id in (1, 2):
        assert c.get_jobs("o/r", run_id).status == "fetched"
    r = c.get_jobs("o/r", 3)
    assert r.status == "blocked_ceiling" and "2 calls" in r.warning
    clock.t += 3601
    assert c.get_jobs("o/r", 3).status == "fetched"


def test_ceiling_not_charged_for_304(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock, max_per_hour=2)      # one 200 charged, one left for a revalidation that turns into a 200
    c.get_jobs("o/r", 7)
    for _ in range(3):
        clock.t += 61
        assert c.get_jobs("o/r", 7).status == "revalidated"


def test_two_viewers_share_one_call(tmp_path):
    gh, clock = FakeGh(), Clock()
    a, b = cache(tmp_path, gh, clock), cache(tmp_path, gh, clock)
    a.get_jobs("o/r", 7)
    assert b.get_jobs("o/r", 7).status == "fresh" and len(gh.api_calls()) == 1


def test_gh_missing_degrades(tmp_path):
    c = ghcache.GhCache(tmp_path / "c.json", run=FakeGh(), clock=Clock(), gh="")
    r = c.get_jobs("o/r", 7)
    assert r.status == "no_gh" and r.jobs == [] and "gh" in r.warning


def test_http_error_keeps_cache_and_reports(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    gh.fail_status = 502
    gh.etag = 'W/"e2"'
    clock.t += 61
    r = c.get_jobs("o/r", 7)
    assert r.status == "error" and "502" in r.warning and len(r.jobs) == 2


def test_timeout_is_an_error_not_a_crash(tmp_path):
    def run(argv, **kw):
        if argv[2] == "rate_limit":
            return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": {"core": {"remaining": 4000}}}), "")
        raise subprocess.TimeoutExpired(argv, 20)
    r = cache(tmp_path, run, Clock()).get_jobs("o/r", 7)
    assert r.status == "error"


def test_corrupt_file_is_empty(tmp_path):
    (tmp_path / "gh-cache.json").write_text("{nope")
    assert cache(tmp_path, FakeGh(), Clock()).get_jobs("o/r", 7).status == "fetched"
    (tmp_path / "gh-cache.json").write_text("[1, 2]")
    assert cache(tmp_path, FakeGh(), Clock()).get_jobs("o/r", 8).status == "fetched"


def test_concurrent_viewers_keep_a_valid_file_and_one_call(tmp_path):
    gh, clock = FakeGh(), Clock()
    results = []

    def viewer():
        results.append(cache(tmp_path, gh, clock).get_jobs("o/r", 7).status)

    threads = [threading.Thread(target=viewer) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results) == ["fetched"] + ["fresh"] * 7 and len(gh.api_calls()) == 1
    assert json.loads((tmp_path / "gh-cache.json").read_text())["entries"]


def test_get_main_reads_the_latest_completed_run_and_shares_the_budget(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock, max_per_hour=3)
    r = c.get_main("o/r")
    assert r.status == "fetched" and (r.main.sha, r.main.verdict, r.main.url) == ("abc1234", "red", "https://example.test/run/9")
    assert r.main.verdict_at.isoformat() == "2026-11-07T09:50:00+00:00"
    assert c.get_main("o/r").status == "fresh"
    assert c.get_jobs("o/r", 7).status == "fetched"
    assert c.get_jobs("o/r", 8).status == "blocked_ceiling"      # the main check was charged to the same hourly ceiling
    clock.t += 61
    assert c.get_main("o/r").status == "blocked_ceiling" and c.get_main("o/r").main.verdict == "red"


# --- back-off and fail-closed (review of #244) ------------------------------------------------------------

class Scripted:
    """A fake `gh` answering `api rate_limit` with `probe` and every other call with the next scripted reply."""

    def __init__(self, replies, probe=4000):
        self.replies, self.probe, self.calls = list(replies), probe, []

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if argv[1:3] == ["api", "rate_limit"]:
            if self.probe is None:
                return subprocess.CompletedProcess(argv, 1, "", "gh: boom")
            return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": {"core": {"remaining": self.probe}}}), "")
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def api_calls(self):
        return [c for c in self.calls if c[2] != "rate_limit"]


def reply(code, headers=None, body="", rc=1):
    return subprocess.CompletedProcess([], rc, http(code, headers, body), "")


def test_429_retry_after_blocks_calls_until_it_has_passed(tmp_path):
    gh, clock = Scripted([reply(429, {"Retry-After": "120"})]), Clock()
    c = cache(tmp_path, gh, clock)
    assert c.get_jobs("o/r", 7).status == "error"
    n = len(gh.api_calls())
    clock.t += 119
    r = c.get_jobs("o/r", 8)
    assert r.status == "blocked_backoff" and len(gh.api_calls()) == n and "pause" in r.warning
    clock.t += 2
    c.get_jobs("o/r", 8)
    assert len(gh.api_calls()) == n + 1


def test_403_with_rate_limit_reset_blocks_until_the_reset(tmp_path):
    clock = Clock()
    gh = Scripted([reply(403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(clock.t) + 600)})])
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    clock.t += 599
    assert c.get_jobs("o/r", 7).status == "blocked_backoff" and len(gh.api_calls()) == 1


def test_403_without_headers_still_backs_off_for_a_minute(tmp_path):
    gh, clock = Scripted([reply(403)]), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    clock.t += 30
    assert c.get_jobs("o/r", 7).status == "blocked_backoff" and len(gh.api_calls()) == 1


def test_backoff_survives_a_new_viewer(tmp_path):
    gh, clock = Scripted([reply(429, {"Retry-After": "300"})]), Clock()
    cache(tmp_path, gh, clock).get_jobs("o/r", 7)
    clock.t += 10
    assert cache(tmp_path, gh, clock).get_main("o/r").status == "blocked_backoff" and len(gh.api_calls()) == 1


def test_failed_probe_fails_closed(tmp_path):
    gh, clock = Scripted([reply(200, body=json.dumps({"jobs": RAW}), rc=0)], probe=None), Clock()
    r = cache(tmp_path, gh, clock).get_jobs("o/r", 7)
    assert r.status == "blocked_unknown_remaining" and gh.api_calls() == []


def test_timeouts_and_failures_are_charged_to_the_ceiling(tmp_path):
    gh, clock = Scripted([subprocess.TimeoutExpired("gh", 20)]), Clock()
    c = cache(tmp_path, gh, clock, max_per_hour=2)
    assert c.get_jobs("o/r", 1).status == "error" and c.get_jobs("o/r", 2).status == "error"
    assert c.get_jobs("o/r", 3).status == "blocked_ceiling" and len(gh.api_calls()) == 2


def test_low_remaining_lifts_after_the_reset_time(tmp_path):
    clock = Clock()
    gh = Scripted([reply(200, {"X-RateLimit-Remaining": "10", "X-RateLimit-Reset": str(int(clock.t) + 900)}, json.dumps({"jobs": RAW}), rc=0)])
    c = cache(tmp_path, gh, clock)
    assert c.get_jobs("o/r", 1).status == "fetched"
    clock.t += 61
    assert c.get_jobs("o/r", 1).status == "blocked_low_remaining"
    clock.t += 900
    gh.probe = 5000
    assert c.get_jobs("o/r", 1).status == "fetched"


def test_remaining_exactly_at_the_floor_calls_and_one_below_does_not(tmp_path):
    for remaining, expected in ((1000, "fetched"), (999, "blocked_low_remaining")):
        gh = FakeGh(remaining=remaining)
        assert cache(tmp_path / str(remaining), gh, Clock()).get_jobs("o/r", 7).status == expected


def test_repo_and_run_id_are_validated_before_any_call(tmp_path):
    gh = FakeGh()
    c = cache(tmp_path, gh, Clock())
    for repo in ("o/r?x=1", "../o/r", "o", "o/r/extra", "o/r\n", ""):
        assert c.get_jobs(repo, 7).status == "error"
        assert c.get_main(repo).status == "error"
    assert c.get_jobs("o/r", "7; rm").status == "error" and gh.calls == []


def test_cache_directory_and_lock_are_private(tmp_path):
    c = cache(tmp_path / "d", FakeGh(), Clock())
    c.get_jobs("o/r", 7)
    assert (tmp_path / "d").stat().st_mode & 0o077 == 0
    assert (tmp_path / "d" / "gh-cache.json.lock").stat().st_mode & 0o077 == 0


EVIL = "evil\x1b[2J\x1b]52;c;QQ==\x07\x9b31m\u202e\r\njob (shard 1)"


def assert_clean(text):
    assert not any(ord(c) < 32 or 0x7f <= ord(c) <= 0x9f or c in "\u202e\u2066" for c in text), repr(text)


def test_hostile_job_fields_from_github_are_cleaned_in_every_field(tmp_path):
    raw = [{"name": EVIL, "status": "completed", "conclusion": "suc\x1bcess\n", "html_url": "javascript:alert(1)"},
           {"name": "ok", "status": "in\x07_progress", "html_url": "https://example.test/j\x1b]8;;"}]
    gh = Scripted([reply(200, body=json.dumps({"jobs": raw}), rc=0)])
    jobs = cache(tmp_path, gh, Clock()).get_jobs("o/r", 7).jobs
    for j in jobs:
        for field in (j.name, j.group, j.state, j.url):
            assert_clean(field)
    assert jobs[0].url == "" and jobs[1].url == ""


def test_hostile_main_verdict_from_github_is_cleaned(tmp_path):
    runs = {"workflow_runs": [{"head_sha": EVIL, "conclusion": EVIL, "updated_at": "2026-11-07T09:50:00Z", "html_url": "https://a.test/\x07"}]}
    gh = Scripted([reply(200, body=json.dumps(runs), rc=0)])
    m = cache(tmp_path, gh, Clock()).get_main("o/r").main
    assert_clean(m.sha) and assert_clean(m.verdict)
    assert m.url == ""


def test_a_tampered_cache_file_is_cleaned_when_read_back(tmp_path):
    """The cache is a file on disk: whatever is in it is as untrusted as an answer from GitHub."""
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    c.get_main("o/r")
    saved = json.loads((tmp_path / "gh-cache.json").read_text())
    for key, e in saved["entries"].items():
        if "jobs" in key:
            e["payload"] = [{"name": EVIL, "group": EVIL, "state": EVIL, "seconds": 5, "url": "javascript:x"}, "not a dict", {"seconds": "x"}]
        else:
            e["payload"] = {"sha": EVIL, "verdict": EVIL, "verdict_at": 7, "url": "file:///etc/passwd"}
    (tmp_path / "gh-cache.json").write_text(json.dumps(saved))
    jobs = c.get_jobs("o/r", 7)
    assert jobs.status == "fresh" and jobs.jobs
    for j in jobs.jobs:
        for field in (j.name, j.group, j.state, j.url):
            assert_clean(field)
    assert jobs.jobs[0].url == "" and jobs.jobs[0].seconds == 5
    main = c.get_main("o/r")
    assert main.status == "fresh" and main.main.url == ""
    assert_clean(main.main.sha) and assert_clean(main.main.verdict)


def test_a_damaged_cache_file_is_started_over(tmp_path):
    (tmp_path / "gh-cache.json").write_bytes(b"\xff\xfe not json")
    r = cache(tmp_path, FakeGh(), Clock()).get_jobs("o/r", 7)
    assert r.status == "fetched"


def test_non_numeric_or_unicode_digit_retry_after_falls_back_to_a_minute(tmp_path):
    for ra in ("\u00b2", "soon", ""):
        gh, clock = Scripted([reply(429, {"Retry-After": ra})]), Clock()
        c = cache(tmp_path / f"d{abs(hash(ra))}", gh, clock)
        c.get_jobs("o/r", 7)
        clock.t += 59
        assert c.get_jobs("o/r", 7).status == "blocked_backoff"
        clock.t += 2
        assert c.get_jobs("o/r", 7).status != "blocked_backoff"


def test_back_off_is_capped_at_an_hour(tmp_path):
    gh, clock = Scripted([reply(429, {"Retry-After": "999999"})]), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    clock.t += 3601
    assert c.get_jobs("o/r", 7).status != "blocked_backoff"


def test_low_remaining_without_a_reset_time_is_asked_again_after_an_hour(tmp_path):
    gh, clock = Scripted([reply(200, {"X-RateLimit-Remaining": "10"}, json.dumps({"jobs": RAW}), rc=0)]), Clock()
    c = cache(tmp_path, gh, clock)
    assert c.get_jobs("o/r", 1).status == "fetched"
    clock.t += 61
    assert c.get_jobs("o/r", 1).status == "blocked_low_remaining"
    clock.t += 3600
    gh.probe = 5000
    assert c.get_jobs("o/r", 1).status == "fetched"


def test_dot_segments_are_not_a_repository(tmp_path):
    gh = FakeGh()
    for repo in ("../..", "./.", "o/..", "../r"):
        assert cache(tmp_path, gh, Clock()).get_main(repo).status == "error"
    assert gh.calls == []


def test_an_existing_loose_cache_directory_is_tightened(tmp_path):
    d = tmp_path / "d"
    d.mkdir(mode=0o755)
    d.chmod(0o755)
    cache(d, FakeGh(), Clock()).get_jobs("o/r", 7)
    assert d.stat().st_mode & 0o077 == 0


# --- the MED/LOW batch after #244 -------------------------------------------------------------------------

def test_a_cache_file_of_the_wrong_shape_is_started_over(tmp_path):
    (tmp_path / "gh-cache.json").write_text(json.dumps(
        {"entries": [1], "calls": "x", "remaining": "lots", "remaining_reset": "soon", "blocked_until": "never"}))
    r = cache(tmp_path, FakeGh(), Clock()).get_jobs("o/r", 7)
    assert r.status == "fetched"


def test_a_future_fetched_at_is_not_fresh(tmp_path):
    gh, clock = FakeGh(), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 7)
    saved = json.loads((tmp_path / "gh-cache.json").read_text())
    for e in saved["entries"].values():
        e["fetched_at"] = clock.t + 10 ** 6
    (tmp_path / "gh-cache.json").write_text(json.dumps(saved))
    assert c.get_jobs("o/r", 7).status != "fresh"


def test_a_header_with_thousands_of_digits_is_not_a_crash(tmp_path):
    gh, clock = Scripted([reply(200, {"X-RateLimit-Remaining": "9" * 5000, "X-RateLimit-Reset": "9" * 5000},
                                json.dumps({"jobs": RAW}), rc=0)]), Clock()
    assert cache(tmp_path, gh, clock).get_jobs("o/r", 7).status == "fetched"


def test_a_429_with_a_huge_retry_after_is_capped_not_a_crash(tmp_path):
    gh, clock = Scripted([reply(429, {"Retry-After": "9" * 5000})]), Clock()
    c = cache(tmp_path, gh, clock)
    assert c.get_jobs("o/r", 7).status == "error"
    clock.t += 3601
    assert c.get_jobs("o/r", 7).status != "blocked_backoff"


def test_gh_output_that_is_not_text_is_an_error_not_a_crash(tmp_path):
    def run(argv, **kw):
        if argv[1:3] == ["api", "rate_limit"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": {"core": {"remaining": 4000}}}), "")
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")
    assert cache(tmp_path, run, Clock()).get_jobs("o/r", 7).status == "error"


def test_a_symlinked_lock_file_is_an_error_not_a_crash(tmp_path):
    (tmp_path / "gh-cache.json.lock").symlink_to(tmp_path / "elsewhere")
    gh = FakeGh()
    r = cache(tmp_path, gh, Clock()).get_jobs("o/r", 7)
    assert r.status == "error" and gh.calls == [] and not (tmp_path / "elsewhere").exists()


def test_a_cache_directory_that_cannot_be_secured_is_an_error_not_a_crash(tmp_path, monkeypatch):
    def deny(*a, **k):
        raise PermissionError(1, "Operation not permitted")
    monkeypatch.setattr(ghcache.os, "chmod", deny)
    gh = FakeGh()
    r = cache(tmp_path, gh, Clock()).get_jobs("o/r", 7)
    assert r.status == "error" and gh.calls == []


def test_a_failed_rate_limit_probe_backs_off_instead_of_probing_on_every_key(tmp_path):
    gh, clock = Scripted([reply(200, body=json.dumps({"jobs": RAW}), rc=0)], probe=None), Clock()
    c = cache(tmp_path, gh, clock)
    assert c.get_jobs("o/r", 7).status == "blocked_unknown_remaining"
    n = len(gh.calls)
    clock.t += 5
    assert c.get_jobs("o/r", 8).status == "blocked_backoff" and len(gh.calls) == n


def test_a_busy_lock_does_not_freeze_the_viewer(tmp_path):
    import fcntl
    import os
    lock = tmp_path / "gh-cache.json.lock"
    fd = os.open(str(lock), os.O_WRONLY | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX)
    try:
        c = cache(tmp_path, FakeGh(), Clock())
        c.lock_wait = 0.3
        r = c.get_jobs("o/r", 7)
        assert r.status == "error" and "busy" in r.warning
    finally:
        os.close(fd)


def run_of(wf, conclusion, sha, at, **extra):
    return {"workflow_id": wf, "head_sha": sha, "conclusion": conclusion, "updated_at": at, "html_url": f"https://example.test/run/{sha}",
            "event": "push", **extra}


def test_main_is_red_when_any_workflow_is_red_even_if_a_newer_run_of_another_is_green():
    body = {"workflow_runs": [run_of(2, "success", "cccc333", "2026-11-07T10:00:00Z"),        # codeql, newest
                              run_of(1, "failure", "bbbb222", "2026-11-07T09:50:00Z"),        # ci
                              run_of(1, "success", "aaaa111", "2026-11-07T09:00:00Z")]}       # an older ci run: superseded
    p = ghcache._main_payload(body)
    assert (p["verdict"], p["sha"]) == ("red", "bbbb222")


def test_main_takes_the_latest_run_of_each_workflow_so_an_old_failure_is_superseded():
    body = {"workflow_runs": [run_of(1, "success", "bbbb222", "2026-11-07T10:00:00Z"),
                              run_of(1, "failure", "aaaa111", "2026-11-07T09:00:00Z"),
                              run_of(2, "success", "aaaa111", "2026-11-07T09:30:00Z")]}
    assert ghcache._main_payload(body)["verdict"] == "green"


def test_main_skips_cancelled_runs_and_counts_a_startup_failure_as_red():
    cancelled_newest = {"workflow_runs": [run_of(1, "cancelled", "bbbb222", "2026-11-07T10:00:00Z"),
                                          run_of(1, "success", "aaaa111", "2026-11-07T09:00:00Z")]}
    p = ghcache._main_payload(cancelled_newest)
    assert (p["verdict"], p["sha"]) == ("green", "aaaa111")
    assert ghcache._main_payload({"workflow_runs": [run_of(1, "startup_failure", "bbbb222", "2026-11-07T10:00:00Z")]})["verdict"] == "red"
    assert ghcache._main_payload({"workflow_runs": [run_of(1, "cancelled", "bbbb222", "2026-11-07T10:00:00Z")]})["verdict"] == "none"


def test_main_endpoint_reads_enough_runs_to_see_every_workflow():
    assert "per_page=1&" not in ghcache.MAIN_ENDPOINT + "&" and "exclude_pull_requests=true" in ghcache.MAIN_ENDPOINT


def test_a_failed_call_is_not_repeated_by_the_next_viewer_within_the_ttl(tmp_path):
    gh, clock = FakeGh(fail_status=500), Clock()
    first = cache(tmp_path, gh, clock).get_main("o/r")
    assert first.status == "error" and len(gh.api_calls()) == 2      # the window and the workflow list: each is tried, a failure ends neither
    clock.t += 30
    again = cache(tmp_path, gh, clock).get_main("o/r")             # another viewer, same file
    assert again.status == "error" and "recently" in again.warning and len(gh.api_calls()) == 2
    clock.t += 31                                                 # past the ttl: asks again
    cache(tmp_path, gh, clock).get_main("o/r")
    assert len(gh.api_calls()) == 4


# --- the verdict of main sees every active workflow, not only the newest runs (review of #247) ------------------

class MainGh:
    """A fake `gh` for the main check: a window of the newest runs, the list of workflows, the runs of one workflow."""

    def __init__(self, window, workflows, per_workflow=None):
        self.window, self.workflows, self.per_workflow, self.calls = window, workflows, per_workflow or {}, []
        self.failing = []           # a call whose endpoint contains one of these answers 500

    def __call__(self, argv, **kw):
        self.calls.append(argv)
        if argv[1:3] == ["api", "rate_limit"]:
            return subprocess.CompletedProcess(argv, 0, json.dumps({"resources": {"core": {"remaining": 4000}}}), "")
        endpoint = argv[3]
        if any(f in endpoint for f in self.failing):
            return subprocess.CompletedProcess(argv, 1, http(500), "gh: HTTP error")
        if "/actions/workflows?" in endpoint:
            body = {"workflows": self.workflows}
        elif "/actions/workflows/" in endpoint:
            wf = int(endpoint.split("/actions/workflows/")[1].split("/")[0])
            body = {"workflow_runs": self.per_workflow.get(wf, [])}
        else:
            body = {"workflow_runs": self.window}
        return subprocess.CompletedProcess(argv, 0, http(200, {"Etag": 'W/"x"'}, json.dumps(body)), "")

    def endpoints(self):
        return [c[3] for c in self.calls if c[2] != "rate_limit"]


def wf_of(wf_id, state="active"):
    return {"id": wf_id, "state": state}


def test_a_rare_workflow_missing_from_the_newest_runs_is_asked_for_by_itself(tmp_path):
    window = [run_of(1, "success", "aaaa111", "2026-11-07T10:00:00Z")]                    # ci only: the rare one fell out of the window
    gh = MainGh(window, [wf_of(1), wf_of(7)], {7: [run_of(7, "failure", "bbbb222", "2026-10-01T10:00:00Z")]})
    r = cache(tmp_path, gh, Clock()).get_main("o/r")
    assert (r.main.verdict, r.main.sha) == ("red", "bbbb222")
    assert any("/actions/workflows/7/runs?" in e and "branch=main" in e and "exclude_pull_requests=true" in e for e in gh.endpoints())
    assert not any("/actions/workflows/1/runs" in e for e in gh.endpoints())             # ci is in the window: no extra call


def test_a_deleted_or_disabled_workflow_does_not_hold_main_red(tmp_path):
    window = [run_of(1, "success", "aaaa111", "2026-11-07T10:00:00Z"), run_of(5, "failure", "bbbb222", "2026-11-07T09:00:00Z"),
              run_of(6, "failure", "cccc333", "2026-11-07T08:00:00Z")]
    gh = MainGh(window, [wf_of(1), wf_of(6, "disabled_manually")])                       # 5 is gone from the list, 6 is disabled
    assert cache(tmp_path, gh, Clock()).get_main("o/r").main.verdict == "green"


def test_a_workflow_with_no_completed_run_on_main_does_not_decide(tmp_path):
    gh = MainGh([run_of(1, "success", "aaaa111", "2026-11-07T10:00:00Z")], [wf_of(1), wf_of(7)], {7: []})
    assert cache(tmp_path, gh, Clock()).get_main("o/r").main.verdict == "green"


def test_the_main_check_is_cached_per_call_so_a_second_check_makes_none(tmp_path):
    gh = MainGh([run_of(1, "success", "aaaa111", "2026-11-07T10:00:00Z")], [wf_of(1), wf_of(7)], {7: [run_of(7, "failure", "bbbb222", "2026-10-01T10:00:00Z")]})
    c = cache(tmp_path, gh, Clock())
    c.get_main("o/r")
    n = len(gh.endpoints())
    r = c.get_main("o/r")
    assert r.status == "fresh" and r.main.verdict == "red" and len(gh.endpoints()) == n


def test_without_the_workflow_list_the_verdict_comes_from_the_window_and_says_so(tmp_path):
    gh = Scripted([reply(200, body=json.dumps({"workflow_runs": [run_of(1, "failure", "aaaa111", "2026-11-07T10:00:00Z")]}), rc=0),
                   reply(500, body="")])
    r = cache(tmp_path, gh, Clock()).get_main("o/r")
    assert r.main.verdict == "red" and r.status == "error" and "workflow" in r.warning


def test_a_run_of_a_fork_on_a_branch_called_main_does_not_decide(tmp_path):
    window = [run_of(1, "failure", "ffff666", "2026-11-07T10:00:00Z", event="pull_request", head_branch="main"),
              run_of(1, "success", "aaaa111", "2026-11-07T09:00:00Z", event="push", head_branch="main")]
    assert ghcache._main_payload({"workflow_runs": window})["verdict"] == "green"


def test_the_endpoints_ask_for_a_hundred_runs_and_only_the_workflow_list_is_new():
    assert "per_page=100" in ghcache.MAIN_ENDPOINT and "branch=main" in ghcache.MAIN_ENDPOINT


def test_a_workflow_whose_newest_runs_were_all_cancelled_is_asked_for_by_itself(tmp_path):
    window = [run_of(1, "success", "aaaa111", "2026-11-07T10:00:00Z"), run_of(7, "cancelled", "bbbb222", "2026-11-07T09:00:00Z")]
    gh = MainGh(window, [wf_of(1), wf_of(7)], {7: [run_of(7, "failure", "cccc333", "2026-10-01T10:00:00Z")]})
    assert cache(tmp_path, gh, Clock()).get_main("o/r").main.verdict == "red"


def test_a_failed_step_keeps_its_cached_runs_and_the_later_steps_still_count(tmp_path):
    window = [run_of(1, "success", "aaaa111", "2026-11-07T10:00:00Z")]
    gh = MainGh(window, [wf_of(1), wf_of(7), wf_of(8)], {7: [run_of(7, "failure", "bbbb222", "2026-10-01T10:00:00Z")],
                                                          8: [run_of(8, "success", "cccc333", "2026-10-02T10:00:00Z")]})
    clock = Clock()
    c = cache(tmp_path, gh, clock)
    assert c.get_main("o/r").main.verdict == "red"
    clock.t += 61                                          # everything is stale
    gh.failing = ["/actions/workflows/7/runs"]             # the rare workflow's step fails; the one after it must still be read
    r = cache(tmp_path, gh, clock).get_main("o/r")
    assert r.status == "error" and r.main.verdict == "red" and r.main.sha == "bbbb222"


def test_a_failed_window_keeps_its_cached_runs_and_the_list_and_workflows_are_still_read(tmp_path):
    gh = MainGh([run_of(1, "failure", "aaaa111", "2026-11-07T10:00:00Z")], [wf_of(1)])
    clock = Clock()
    assert cache(tmp_path, gh, clock).get_main("o/r").main.verdict == "red"
    clock.t += 61
    gh.failing = ["/actions/runs?"]
    gh.workflows = [wf_of(1), wf_of(7)]
    gh.per_workflow = {7: [run_of(7, "success", "bbbb222", "2026-10-01T10:00:00Z")]}
    before = len(gh.endpoints())
    r = cache(tmp_path, gh, clock).get_main("o/r")
    assert r.main.verdict == "red" and r.status == "error"
    assert any("/actions/workflows/7/runs" in e for e in gh.endpoints()[before:])


def test_a_green_that_misses_a_step_with_nothing_cached_is_not_a_verdict(tmp_path):
    gh = MainGh([run_of(1, "success", "aaaa111", "2026-11-07T10:00:00Z")], [wf_of(1), wf_of(7)], {7: [run_of(7, "failure", "bbbb222", "2026-10-01T10:00:00Z")]})
    gh.failing = ["/actions/workflows/7/runs"]             # the rare workflow could not be read and was never cached
    r = cache(tmp_path, gh, Clock()).get_main("o/r")
    assert r.status == "error" and r.main.verdict == "none"


def test_more_than_the_cap_of_missing_workflows_is_warned_about(tmp_path):
    n = ghcache.MAX_EXTRA_WORKFLOWS + 3
    gh = MainGh([run_of(1, "success", "aaaa111", "2026-11-07T10:00:00Z")], [wf_of(i) for i in range(1, n + 1)])
    r = cache(tmp_path, gh, Clock(), max_per_hour=500).get_main("o/r")
    assert r.status == "fetched" and "workflows are missing" in r.warning


def test_a_run_triggered_by_a_fork_or_a_comment_is_not_a_run_of_main():
    window = [run_of(1, "failure", "ffff666", "2026-11-07T10:00:00Z", event="workflow_run"),
              run_of(2, "failure", "eeee555", "2026-11-07T10:00:00Z", event="pull_request_review"),
              run_of(3, "failure", "dddd444", "2026-11-07T10:00:00Z", event="workflow_run", head_repository={"full_name": "evil/r"},
                     repository={"full_name": "o/r"}),
              run_of(4, "success", "aaaa111", "2026-11-07T09:00:00Z")]
    p = ghcache._main_payload({"workflow_runs": window})
    assert p["verdict"] == "red" and p["sha"] == "ffff666"                 # a workflow_run of this repository still counts
    assert ghcache._main_payload({"workflow_runs": window[1:3]})["verdict"] == "none"


def test_a_corrupt_cached_conclusion_does_not_raise():
    assert ghcache._decide([{"workflow": 1, "conclusion": ["x"], "event": "push"}])["verdict"] == "none"


def test_failed_marks_older_than_the_ttl_are_dropped_when_the_file_is_read(tmp_path):
    gh, clock = FakeGh(fail_status=500), Clock()
    c = cache(tmp_path, gh, clock)
    c.get_jobs("o/r", 1)
    c.get_jobs("o/r", 2)
    assert len(json.loads((tmp_path / "gh-cache.json").read_text())["failed"]) == 2
    clock.t += 61
    cache(tmp_path, FakeGh(), clock).get_jobs("o/r", 3)
    assert json.loads((tmp_path / "gh-cache.json").read_text())["failed"] == {}
