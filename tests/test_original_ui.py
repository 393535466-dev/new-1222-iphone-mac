"""Freeze 1.2 (aa00b63) UI, excluding cache and release labels."""
import hashlib
from pathlib import Path
import re
import unittest

ROOT = Path(__file__).resolve().parents[1]


def digest(name, content):
    if name == "phone/index.html":
        content = re.sub(rb"([?]v=)\d+\.\d+\.\d+-\d+", rb"\1VERSION", content)
        content = re.sub("掌控 [0-9.]+ · 构建 [0-9]+".encode(), b"BUILD", content)
    return hashlib.sha256(content).hexdigest()


class OriginalUI(unittest.TestCase):
    def test_original_layout(self):
        expected = {
            "native/PhoneMacApp.swift": "4cb581e60e5456c5147009dd7283c60232605792434ef7588453275b790d784f",
            "phone/index.html": "ec115e0f31298a9cd7a544522b03dbae68270d6dddea895e4555675f5747fb5d",
            "phone/style.css": "d7635ec0fdef1e7f47ec3d99dc0c3c8264e09682cd95f3c0a10680134972bb12",
        }
        for name, checksum in expected.items():
            with self.subTest(name=name):
                self.assertEqual(digest(name, (ROOT / name).read_bytes()), checksum)
