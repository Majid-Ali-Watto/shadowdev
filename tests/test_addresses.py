"""`python -m shadowdev addresses`: where the desktop tray asks for /health, and what it opens."""
import dataclasses
import tempfile
import unittest
from pathlib import Path

from shadowdev.__main__ import addresses
from tests.helpers import make_cfg


class AddressesTest(unittest.TestCase):
    def test_the_local_address_and_the_page(self):
        cfg = dataclasses.replace(make_cfg(Path(tempfile.mkdtemp())), port=8080)
        self.assertEqual(addresses(cfg), {"local": "http://127.0.0.1:8080", "page": "http://localhost:8080",
                                          "log": str(cfg.data_dir / "logs" / "shadowdev.log")})
        for listening, asked in (("0.0.0.0", "127.0.0.1"), ("", "127.0.0.1"), ("::1", "[::1]"), ("10.0.0.5", "10.0.0.5")):  # noqa: S104
            self.assertEqual(addresses(dataclasses.replace(cfg, host=listening))["local"], f"http://{asked}:8080")


if __name__ == "__main__":
    unittest.main()
