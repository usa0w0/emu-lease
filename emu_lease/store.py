"""貸し出しの記録。読み書きは必ず transaction() の中で行う。"""

import contextlib
import fcntl
import json
import os

from . import owner as owners
from .errors import LeaseError


class Store:
    def __init__(self, home):
        self.home = home
        self.path = home / "state.json"

    @contextlib.contextmanager
    def transaction(self):
        """排他したまま状態を渡し、例外なく抜けた時だけ保存する。"""
        self.home.mkdir(parents=True, exist_ok=True)
        # state.json は保存のたびに置き換わるので、ロックは別のファイルで取る
        with open(self.home / "lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self._read()
            before = json.dumps(state, sort_keys=True)
            yield state
            if json.dumps(state, sort_keys=True) != before:
                self._write(state)

    @contextlib.contextmanager
    def slot_lock(self, slot):
        """1台の起動と停止が重ならないようにする。transaction の外側で取る。"""
        self.home.mkdir(parents=True, exist_ok=True)
        with open(self.home / f"slot-{slot}.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _read(self):
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {"leases": {}, "queue": []}
        try:
            state = json.loads(text)
            state["leases"].items()
            state.setdefault("queue", []).copy()
            return state
        except (ValueError, KeyError, TypeError, AttributeError):
            # 空とみなすと、使用中の台を二重に貸してしまう
            raise LeaseError(f"状態のファイルが壊れています: {self.path}")

    def _write(self, state):
        temp = self.path.with_suffix(".tmp")
        with open(temp, "w", encoding="utf-8") as f:
            json.dump(state, f, ensure_ascii=False, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp, self.path)


def slot_of(state, owner):
    for slot, lease in state["leases"].items():
        if owners.same(lease["owner"], owner):
            return int(slot)
    return None


def reserve(state, slots, owner, now, unavailable=lambda slot: False):
    """1台確保して番号を返す。すでに確保していれば同じ番号、空きがなければ None。"""
    held = slot_of(state, owner)
    if held is not None:
        return held
    for slot in range(1, slots + 1):
        if str(slot) not in state["leases"] and not unavailable(slot):
            state["leases"][str(slot)] = {"owner": owner, "acquired_at": now}
            return slot
    return None


def held_slot(state, owner):
    slot = slot_of(state, owner)
    if slot is None and owners.is_user(owner):
        raise LeaseError(
            "ユーザーの台は確保されていません。emu-lease acquire --user で確保してください"
        )
    if slot is None:
        raise LeaseError(
            "このセッションが確保している台はありません（長く使わないと、自動で返却されます）。"
            "emu-lease acquire で確保してください"
        )
    return slot
