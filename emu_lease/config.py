import json
import os
from pathlib import Path

from .errors import LeaseError

# avd と sdk は、None なら自動で探す
DEFAULTS = {"slots": 2, "avd": None, "sdk": None, "boot_timeout": 180}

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
    slots, boot_timeout = config["slots"], config["boot_timeout"]
    if type(slots) is not int or not 1 <= slots <= MAX_SLOTS:
        raise LeaseError(f"slots は 1〜{MAX_SLOTS} の整数にしてください: {slots!r}")
    if type(boot_timeout) not in (int, float) or boot_timeout <= 0:
        raise LeaseError(f"boot_timeout は正の秒数にしてください: {boot_timeout!r}")
    for key in ("avd", "sdk"):
        if config[key] is not None and not isinstance(config[key], str):
            raise LeaseError(f"{key} は文字列にしてください: {config[key]!r}")
    return config


def port(slot):
    return FIRST_PORT + (slot - 1) * 2


def serial(slot):
    return f"emulator-{port(slot)}"
