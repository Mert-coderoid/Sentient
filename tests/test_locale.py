"""A Turkish system must not break the database (Python before 3.13 reads SQL keywords with the C library)."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

CODE = """
import locale
try:
    locale.setlocale(locale.LC_CTYPE, "tr_TR.UTF-8")
except locale.Error:
    raise SystemExit(77)
import sentient, sqlite3
db = sqlite3.connect(":memory:")
db.execute("CREATE TABLE t(a)")
assert db.execute("INSERT INTO t VALUES(1)").rowcount == 1
assert db.in_transaction
"""


def test_inserts_work_under_a_turkish_locale():
    out = subprocess.run([sys.executable, "-c", CODE], capture_output=True, text=True, timeout=60,
                         env={**os.environ, "LC_ALL": "tr_TR.UTF-8"})
    if out.returncode == 77:
        pytest.skip("no Turkish locale here")
    assert out.returncode == 0, out.stderr
