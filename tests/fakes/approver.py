# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Fake approver backend for tests (not shipped): the token is an HMAC of the order digest, jti and approved_at
under a fixed key, with the claims beside it (`verify` returns them from inside the token)."""
import hmac
import itertools
from datetime import datetime, timezone

from herdr_kit.approval import Approval, Approver, Claims

KEY = b"test-approver-key-not-a-secret"


def sign(order, jti, approved_at):
    msg = "\n".join([order.digest(), jti, approved_at]).encode()
    return hmac.new(KEY, msg, "sha256").hexdigest()


class FakeApprover(Approver):
    def __init__(self, approved_at=None):
        self._seq = itertools.count(1)
        self._polled = set()
        self._orders = {}
        self._approved_at = approved_at

    def request(self, order):
        handle = f"fake-{next(self._seq)}"
        self._orders[handle] = order
        return handle

    def poll(self, handle):
        if handle not in self._polled:
            self._polled.add(handle)
            return "pending"
        at = self._approved_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        jti = f"jti-{handle}"
        return Approval(token=sign(self._orders[handle], jti, at) + f"|{jti}|{at}", jti=jti, approved_at=at, backend="fake")

    def verify(self, order, approval):
        """Claims (jti, approved_at) read from inside the token: the fake keeps them beside the HMAC in the token."""
        try:
            mac, jti, approved_at = approval.token.split("|", 2)
        except ValueError:
            return "token does not match the order"
        if not hmac.compare_digest(mac, sign(order, jti, approved_at)):
            return "token does not match the order"
        return Claims(jti=jti, approved_at=approved_at)
