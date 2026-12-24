import json
import os
from pathlib import Path

from .errors import LeaseError

DEFAULTS = {"slots": 2}

FIRST_PORT = 5554
# adb が自動で見つけるエミュレータのポートは 5554〜5584 の偶数
MAX_SLOTS = 16


def home_dir():
    return Path(os.environ.get("EMU_LEASE_HOME") or Path.home() / ".emu-lease")


def load(home):
    path = home / "config.json"
    config = dict(DEFAULTS)
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
        except ValueError as e:
            raise LeaseError(f"設定ファイルを読めません: {path}: {e}")
        if not isinstance(loaded, dict):
            raise LeaseError(f"設定ファイルの形が違います: {path}")
        unknown = sorted(set(loaded) - set(DEFAULTS))
        if unknown:
            raise LeaseError(f"設定ファイルに知らない項目があります: {', '.join(unknown)}")
        config.update(loaded)
    slots = config["slots"]
    if type(slots) is not int or not 1 <= slots <= MAX_SLOTS:
        raise LeaseError(f"slots は 1〜{MAX_SLOTS} の整数にしてください: {slots!r}")
    return config


def serial(slot):
    return f"emulator-{FIRST_PORT + (slot - 1) * 2}"
