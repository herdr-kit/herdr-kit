# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Approver interface for signed orders: the order digest, the backend contract and the one-time `jti` store.

An order is bound to its digest (sha256 of the canonical `{to, body, created_at, nonce}`); an approval is a token
that a backend can verify against that digest, plus a one-time id (`jti`) that is never accepted twice. No backend
ships in this delivery and there is no network or crypto code here: verification belongs to a backend, registered
in `BACKENDS`. Tests use a fake backend.

Honest limit: an agent running as the same user can change the verifier's code or the `jti` file. This module does
not stop that. It raises the bar from one `--from` flag to a code change that leaves a trace.
"""
import abc
import fcntl
import json
import os
import secrets
import hashlib
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from . import config as config_mod

JTI_TTL = 86400          # seconds an approval is good for, counted from `approved_at`
CLOCK_SKEW = 300         # seconds an `approved_at` may lie ahead of this clock
JTI_KEEP = 86400         # entries are kept this long past their expiry


@dataclass(frozen=True)
class Order:
    to: str
    body: str
    created_at: str
    nonce: str

    def canonical(self):
        text = json.dumps({"to": self.to, "body": self.body, "created_at": self.created_at, "nonce": self.nonce},
                          sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        try:
            return text.encode()
        except UnicodeEncodeError:          # a lone surrogate
            raise ValueError("order is not valid UTF-8") from None

    def digest(self):
        return hashlib.sha256(self.canonical()).hexdigest()


def new_order(to, body, now=None):
    now = now or datetime.now(timezone.utc)
    order = Order(to=to, body=body, created_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"), nonce=secrets.token_hex(16))
    order.canonical()                       # raises ValueError for text that is not valid UTF-8
    return order


@dataclass(frozen=True)
class Approval:
    token: str = field(repr=False)     # a secret: never in a log line or a traceback
    jti: str
    approved_at: str
    backend: str


@dataclass(frozen=True)
class Claims:
    """What a backend verified from inside the token. `check` trusts these, never the plain `Approval` fields."""
    jti: str
    approved_at: str


class Approver(abc.ABC):
    @abc.abstractmethod
    def request(self, order: Order) -> str:
        """Ask for approval; returns a handle."""

    @abc.abstractmethod
    def poll(self, handle: str) -> "Approval | str":
        """An `Approval`, or `"pending"` or `"denied"`."""

    @abc.abstractmethod
    def verify(self, order: Order, approval: Approval) -> "Claims | str":
        """The verified `Claims` (jti, approved_at, taken from inside the token) when the approval is valid for
        exactly this order, else the reason as a string."""


BACKENDS: dict[str, Callable[[dict], Approver]] = {}


def backend(name, settings):
    if name not in BACKENDS:
        known = ", ".join(sorted(BACKENDS)) or "none"
        raise KeyError(f"unknown approver backend {name!r}; known backends: {known}")
    return BACKENDS[name](settings)


class StoreUnreadable(Exception):
    """The jti store exists but cannot be read or parsed: an approval is refused rather than replayable."""


class JtiStore:
    """Used `jti`s in `<state_dir>/approval/jti.json` (0600), under an `flock` for the whole read-modify-write."""

    def __init__(self):
        self.path = config_mod.state_dir() / "approval" / "jti.json"

    @contextmanager
    def _locked(self):
        d = self.path.parent
        try:
            d.mkdir(parents=True, exist_ok=True, mode=0o700)
            os.chmod(d, 0o700)
            fd = os.open(str(d / "jti.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            raise StoreUnreadable from None
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)        # closing releases the lock

    def _read(self):
        try:
            data = json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            raise StoreUnreadable from None
        if not isinstance(data, dict):
            raise StoreUnreadable
        return data

    def _write(self, data):
        tmp = self.path.with_name(f"jti.json.{os.getpid()}.tmp")
        try:
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump(data, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise
        os.chmod(self.path, 0o600)

    def use(self, jti, exp):
        """True and remembered on first use; False when seen before. Entries past `exp` + 1 day are pruned."""
        now = datetime.now(timezone.utc).timestamp()
        with self._locked():
            data = {k: v for k, v in self._read().items()
                    if isinstance(v, (int, float)) and v + JTI_KEEP >= now}
            fresh = jti not in data
            if fresh:
                data[jti] = exp
            self._write(data)
            return fresh


def _parse_utc(text):
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def check(approver, order, approval, store, now=None):
    """None when the approval is valid for this order, fresh and unused; else the reason. A `jti` is spent only by a
    valid, fresh approval, so a bad token, an expired or a future approval never burns one. `now` is for tests."""
    claims = approver.verify(order, approval)
    if not isinstance(claims, Claims):
        return claims or "approval not verified"
    if not isinstance(claims.jti, str):         # 1 and "1" must never be two different ids
        return "jti must be a string"
    if (claims.jti, claims.approved_at) != (approval.jti, approval.approved_at):
        return "approval fields do not match the token"
    approved = _parse_utc(claims.approved_at)
    if approved is None:
        return "bad approved_at"
    exp = (approved + timedelta(seconds=JTI_TTL)).timestamp()
    now = datetime.now(timezone.utc).timestamp() if now is None else now
    if now > exp:
        return "approval expired"
    if approved.timestamp() > now + CLOCK_SKEW:
        return "approval from the future"
    try:
        fresh = store.use(claims.jti, exp)
    except StoreUnreadable:
        return "jti store unreadable"
    if not fresh:
        return "approval already used"
    return None
