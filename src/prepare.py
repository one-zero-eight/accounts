"""Prepare local settings without generating or copying production signing keys."""

import secrets
import shutil
from pathlib import Path

import yaml

BASE_DIR = Path(__file__).resolve().parents[1]
SETTINGS_TEMPLATE = BASE_DIR / "settings.example.yaml"
SETTINGS_FILE = BASE_DIR / "settings.yaml"


def prepare() -> None:
    if not SETTINGS_FILE.exists():
        shutil.copy(SETTINGS_TEMPLATE, SETTINGS_FILE)
    settings = yaml.safe_load(SETTINGS_FILE.read_text())
    if not settings.get("auth", {}).get("session_secret_key"):
        settings.setdefault("auth", {})["session_secret_key"] = secrets.token_hex(32)
        SETTINGS_FILE.write_text(yaml.safe_dump(settings, sort_keys=False))
        SETTINGS_FILE.chmod(0o600)
    print("Local settings ready. Start MongoDB, then Accounts; development signing keys persist in MongoDB.")
    print("For local login, configure prod_accounts.api_key with your inh_svc_dev_ key (accounts/read-users).")


if __name__ == "__main__":
    prepare()
