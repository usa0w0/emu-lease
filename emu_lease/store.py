"""貸し出しの記録。読み書きは必ず transaction() の中で行う。"""

import contextlib
import fcntl
import json
import os
import time

from . import owner as owners
from .errors import LeaseError, NoFreeSlot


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

    def _read(self):
        try:
            text = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {"leases": {}}
        try:
            state = json.loads(text)
            state["leases"].items()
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


def acquire(store, slots, owner, now=time.time):
    """1台確保して番号を返す。すでに確保していれば同じ番号を返す。"""
    with store.transaction() as state:
        held = slot_of(state, owner)
        if held is not None:
            return held
        for slot in range(1, slots + 1):
            if str(slot) not in state["leases"]:
                state["leases"][str(slot)] = {"owner": owner, "acquired_at": now()}
                return slot
    raise NoFreeSlot("空いている台がありません")


def release(store, owner):
    """自分の台を返却して番号を返す。"""
    with store.transaction() as state:
        slot = slot_of(state, owner)
        if slot is None:
            raise LeaseError("このセッションが確保している台はありません")
        del state["leases"][str(slot)]
        return slot
