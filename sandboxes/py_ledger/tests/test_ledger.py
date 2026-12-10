"""Unit tests for py_ledger baseline."""

import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from py_ledger import retry, router  # noqa: E402


class TestPyLedger(unittest.TestCase):
    def test_fetch_with_retry_succeeds_first_try(self) -> None:
        out = retry.fetch_with_retry(lambda u, headers=None: {"url": u, "ok": True}, "https://internal/ping")
        self.assertTrue(out["ok"])

    def test_format_error_shape(self) -> None:
        err = router.format_error("bad_request", "invalid")
        self.assertEqual(err["error"]["code"], "bad_request")


if __name__ == "__main__":
    unittest.main()
