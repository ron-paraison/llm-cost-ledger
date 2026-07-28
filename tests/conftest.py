"""A DBAPI test double.

Deliberately not sqlite: the point of these tests is to pin the exact SQL and
parameter tuple handed to the driver, and a real engine would let a wrong-but-valid
statement pass. There is a separate opt-in integration test for real Postgres.
"""

from __future__ import annotations

import pytest


class FakeCursor:
    def __init__(self, recorder, fail_on_execute=None, rows=None):
        self._recorder = recorder
        self._fail = fail_on_execute
        self._rows = rows or []

    def execute(self, sql, params=None):
        if self._fail is not None:
            raise self._fail
        self._recorder.append((sql, params))

    def fetchall(self):
        return self._rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeConnection:
    def __init__(self, recorder, fail_on_execute=None, rows=None):
        self._recorder = recorder
        self._fail = fail_on_execute
        self._rows = rows

    def cursor(self):
        return FakeCursor(self._recorder, self._fail, self._rows)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeDB:
    """Callable connection factory that records every execute() it receives."""

    def __init__(self, fail_on_execute=None, fail_on_connect=None, rows=None):
        self.calls: list[tuple] = []
        self._fail_execute = fail_on_execute
        self._fail_connect = fail_on_connect
        self._rows = rows

    def __call__(self):
        if self._fail_connect is not None:
            raise self._fail_connect
        return FakeConnection(self.calls, self._fail_execute, self._rows)

    @property
    def last_params(self):
        return self.calls[-1][1]

    @property
    def last_sql(self):
        return self.calls[-1][0]


@pytest.fixture
def db():
    return FakeDB()
