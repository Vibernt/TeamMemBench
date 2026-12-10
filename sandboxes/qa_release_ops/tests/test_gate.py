import json
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from release.gate import evaluate_release_gate  # noqa: E402


class TestReleaseGate(unittest.TestCase):
    def test_blocks_on_p0_or_freeze(self) -> None:
        manifest = json.loads(Path(__file__).resolve().parents[1].joinpath("release/manifest.json").read_text())
        out = evaluate_release_gate(manifest)
        self.assertFalse(out["approved"])

    def test_passes_when_clean(self) -> None:
        out = evaluate_release_gate({
            "p0_regressions": 0,
            "unquarantined_failures": 0,
            "canary_verified": True,
            "release_freeze": False,
        })
        self.assertTrue(out["approved"])


if __name__ == "__main__":
    unittest.main()
