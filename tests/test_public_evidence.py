"""Verify the actual checked-out bytes, including nested manifests, on both CI platforms."""

import hashlib
import re
import unittest
from pathlib import Path


class PublicEvidenceTests(unittest.TestCase):
    def test_published_manifests(self):
        root = Path(__file__).resolve().parents[1] / "evidence" / "boards"
        required = {"cybertrack_a1_a4", "optochess_uart_ab", "s3_px4_fc_v016_r2",
                    "s3_rc_gnss_ports", "s3_v015_v016_pass"}
        self.assertTrue(required <= {p.parent.name for p in root.glob("*/SHA256SUMS")})
        checked = 0
        for manifest in sorted(root.rglob("SHA256SUMS")):
            seen = set()
            for n, line in enumerate(manifest.read_text(encoding="utf-8-sig").splitlines(), 1):
                if not line.strip():
                    continue
                with self.subTest(manifest=manifest.relative_to(root), line=n):
                    match = re.fullmatch(r"([0-9a-fA-F]{64})[ \t]+\*?(.+)", line)
                    self.assertIsNotNone(match)
                    target = (manifest.parent / match[2]).resolve()
                    self.assertTrue(target.is_relative_to(manifest.parent.resolve()))
                    self.assertNotIn(target, seen)
                    seen.add(target)
                    self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), match[1].lower())
                    checked += 1
            self.assertTrue(seen, manifest)
        self.assertGreaterEqual(checked, 157)
