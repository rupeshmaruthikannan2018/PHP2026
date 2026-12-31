"""Run on Windows: python tests/windows_vault.py. Checks the real Windows calls behind the vault in a folder of its own that is deleted again."""

import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from agentsec.vault import Vault  # noqa: E402

assert sys.platform == "win32", "this check is for Windows"
os.environ.pop("AGENTSEC_VAULT_PASSPHRASE", None)
with tempfile.TemporaryDirectory() as folder:
    v = Vault(Path(folder))
    v.store("https://shop.test", "asha", "secret-7")
    key = (Path(folder) / "vault.key").read_bytes()
    assert key.startswith(b"DPAPI1:"), "the key is sealed"
    again = Vault(Path(folder))
    assert again.reveal(again.lease("https://shop.test"), "https://shop.test") == ("asha", "secret-7")
print("ok: the key is sealed by Windows and opens again")
