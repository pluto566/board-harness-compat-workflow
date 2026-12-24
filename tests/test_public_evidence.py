"""Verify the actual checked-out bytes, including nested manifests, on both CI platforms."""

import hashlib
import re
import tarfile
import unittest
from pathlib import Path

from harness.evidence import load_workspace_manifest


class PublicEvidenceTests(unittest.TestCase):
    def test_published_manifests(self):
        root = Path(__file__).resolve().parents[1] / "evidence" / "boards"
        required = {"cybertrack_a1_a4", "optochess_uart_ab", "s3_px4_fc_v016_r2"}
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
        self.assertGreaterEqual(checked, 91)

    def test_all_public_workspaces_replay_without_parent_traversal(self):
        root = Path(__file__).resolve().parents[1] / "evidence" / "boards"
        expected = {
            "cybertrack_a1_a4/workspace.json",
            "optochess_uart_ab/workspace.json",
            "s3_px4_fc_v016_r2/workspace_j5.json",
            "s3_px4_fc_v016_r2/workspace_j6.json",
            "s3_px4_fc_v016_r2/workspace_v015_v016.json",
            "simplefoc_shield_v4/workspace.json",
        }
        found = {p.relative_to(root).as_posix() for p in root.rglob("workspace*.json")}
        self.assertEqual(found, expected)
        for rel in sorted(expected):
            ws_path = root / rel
            with self.subTest(workspace=rel):
                self.assertNotIn("..", ws_path.read_text(encoding="utf-8"))
                loaded = load_workspace_manifest(ws_path)
                self.assertTrue(loaded.workspace.boards)

    def test_cybertrack_upstream_archive_is_deterministic_and_complete(self):
        archive = (
            Path(__file__).resolve().parents[1]
            / "evidence"
            / "boards"
            / "cybertrack_a1_a4"
            / "upstream_eprj3_a1_a4.tar.xz"
        )
        with tarfile.open(archive, "r:xz") as tf:
            members = tf.getmembers()
        self.assertEqual(len(members), 51)
        names = [m.name for m in members]
        self.assertEqual(names, sorted(names))
        for m in members:
            self.assertEqual((m.uid, m.gid, m.mtime, m.mode), (0, 0, 0, 0o644))
