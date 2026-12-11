import json
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EXT = "EXT_meshopt_compression"
KHR = "KHR_meshopt_compression"


def document(uri="mesh.fallback.bin", required=False, ext=EXT):
    return {"asset": {"version": "2.0"}, "extensionsUsed": [ext],
            "extensionsRequired": [ext] if required else [],
            "buffers": [{"byteLength": 24},
                        {"byteLength": 12, **({"uri": uri} if uri is not None else {})}],
            "bufferViews": [
                {"buffer": 1, "byteOffset": 4, "byteLength": 8,
                 "extensions": {ext: {"buffer": 0, "byteOffset": 0, "byteLength": 4,
                                      "byteStride": 4, "count": 2, "mode": "ATTRIBUTES"}}}]}


def encode(doc):
    j = json.dumps(doc, separators=(",", ":")).encode()
    j += b" " * (-len(j) % 4)
    return (struct.pack("<4sIII4s", b"glTF", 2, 28 + len(j) + 24, len(j), b"JSON")
            + j + struct.pack("<I4s", 24, b"BIN\x00") + bytes(24))


class CLITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.asset = self.root / "mesh.glb"
        self.bin = self.root / "mesh.fallback.bin"

    def run_cli(self, doc, *args):
        self.asset.write_bytes(encode(doc))
        return subprocess.run([sys.executable, "-B", str(ROOT / "meshopt_sidecar_audit.py"),
                               str(self.asset), *args], text=True, capture_output=True, timeout=10)

    def test_present_sidecar_counts_real_file_not_views(self):
        self.bin.write_bytes(bytes(14))
        r = self.run_cli(document())
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        row = out["fallback_sidecars"][0]
        self.assertEqual((row["referenced_bytes"], row["declared_bytes"], row["actual_file_bytes"]),
                         (8, 12, 14))
        self.assertEqual(out["glb_plus_present_sidecar_bytes"], self.asset.stat().st_size + 14)

    def test_missing_optional_sidecar_changes_only_dual_profile(self):
        r = self.run_cli(document())
        self.assertEqual(r.returncode, 1, r.stderr)
        out = json.loads(r.stdout)
        self.assertEqual(out["fallback_sidecars"][0]["status"], "missing")
        self.assertIsNone(out["fallback_sidecars"][0]["actual_file_bytes"])
        self.assertFalse(out["core_fallback_profile_ready"])
        r = self.run_cli(document(), "--profile", "meshopt")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(json.loads(r.stdout)["core_fallback_profile_ready"])

    def test_short_sidecar_is_distinct_from_absent(self):
        self.bin.write_bytes(bytes(11))
        r = self.run_cli(document())
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(json.loads(r.stdout)["fallback_sidecars"][0]["status"], "short")

    def test_meshopt_required_placeholder_is_not_missing(self):
        for ext in (EXT, KHR):
            with self.subTest(ext=ext):
                r = self.run_cli(document(None, required=True, ext=ext), "--profile", "meshopt")
                self.assertEqual(r.returncode, 0, r.stderr)
                out = json.loads(r.stdout)
                self.assertEqual(out["fallback_sidecars"], [])
                self.assertEqual(out["logical_placeholder_view_bytes"], 8)
                self.assertFalse(out["core_fallback_profile_ready"])
                self.assertEqual(self.run_cli(document(None, required=True, ext=ext)).returncode, 1)

    def test_required_flag_blocks_dual_even_if_file_present(self):
        self.bin.write_bytes(bytes(12))
        r = self.run_cli(document(required=True))
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(json.loads(r.stdout)["fallback_sidecars"][0]["status"], "present")

    def test_multiple_views_path_aliases_count_real_file_once(self):
        self.bin.write_bytes(bytes(12))
        d = document("mesh%2efallback.bin")
        d["buffers"].append({"byteLength": 12, "uri": "mesh.fallback.bin"})
        d["bufferViews"].append(dict(d["bufferViews"][0], buffer=2, byteOffset=0))
        r = self.run_cli(d)
        self.assertEqual(r.returncode, 0, r.stderr)
        o = json.loads(r.stdout)
        self.assertEqual(o["sidecar_file_bytes_present"], 12)
        self.assertEqual(o["fallback_sidecars"][0]["buffer_indices"], [1, 2])
        self.assertEqual(o["fallback_sidecars"][0]["referenced_bytes"], 12)

    def test_unsupported_reference_profiles_fail_closed(self):
        for uri in ("https://example.test/x.bin", "sub/x.bin", "out.bin?q=1", "a.txt"):
            with self.subTest(uri=uri):
                r = self.run_cli(document(uri))
                self.assertEqual((r.returncode, r.stdout), (2, ""))
                self.assertIn("simple sibling", r.stderr)
        doc = document()
        doc["bufferViews"].append({"buffer": 1, "byteLength": 1})
        self.assertEqual(self.run_cli(doc).returncode, 2)

    def test_nonregular_sidecar_fails_closed(self):
        self.bin.mkdir()
        self.assertIn("not a regular file", self.run_cli(document()).stderr)
        self.bin.rmdir()
        if os.name != "nt":
            target = self.root / "target.bin"
            target.write_bytes(bytes(12))
            self.bin.symlink_to(target)
            r = self.run_cli(document())
            self.assertEqual((r.returncode, r.stdout), (2, ""))

    def test_invalid_bounds_and_unrequired_placeholders(self):
        d = document()
        d["bufferViews"][0]["extensions"][EXT]["byteOffset"] = 23
        self.assertIn("range outside", self.run_cli(d).stderr)
        self.assertIn("placeholder requires", self.run_cli(document(None)).stderr)

    def test_real_exporter_variants_and_staging_loss(self):
        examples = ROOT / "examples"
        for codec, compressed in (("ext", 115), ("khr", 83)):
            with self.subTest(codec=codec):
                optional = examples / f"{codec}-optional.glb"
                required = examples / f"{codec}-required.glb"
                def run(p, *args):
                    return subprocess.run([sys.executable, "-B", str(ROOT / "meshopt_sidecar_audit.py"),
                                           str(p), *args], capture_output=True, text=True, timeout=10)
                dual = run(optional)
                req = run(required, "--profile", "meshopt")
                self.assertEqual((dual.returncode, req.returncode), (0, 0), (dual.stderr, req.stderr))
                a, b = json.loads(dual.stdout), json.loads(req.stdout)
                self.assertEqual(a["embedded_compressed_view_bytes"], compressed)
                self.assertEqual(a["sidecar_file_bytes_present"], 44)
                self.assertEqual(a["fallback_sidecars"][0]["referenced_bytes"], 42)
                self.assertEqual(b["logical_placeholder_view_bytes"], 42)
                self.assertEqual(b["fallback_sidecars"], [])
                self.assertEqual(run(required).returncode, 1)
                self.asset.write_bytes(optional.read_bytes())  # Only the GLB reached staging.
                self.assertEqual(run(self.asset).returncode, 1)
                self.assertEqual(run(self.asset, "--profile", "meshopt").returncode, 0)
