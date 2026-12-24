"""空き待ちの列。

状態の "queue" に、頼んだ順で並べる。waiter は待っているプロセスで、時間切れで
待つのをやめた時は None にして、順番だけを残す。
"""

from . import owner as owners

# 時間切れの後、順番を残しておく秒数
KEEP_SECONDS = 600


def _find(state, owner):
    for entry in state["queue"]:
        if owners.same(entry["owner"], owner):
            return entry
    return None


def join(state, owner, waiter, now):
    """列に入る。すでに入っていれば、順番を変えずに待つプロセスだけを替える。"""
    entry = _find(state, owner)
    if entry is None:
        entry = {"owner": owner, "since": now}
        state["queue"].append(entry)
    entry["waiter"] = waiter
    entry.pop("paused_at", None)


def pause(state, owner, now):
    entry = _find(state, owner)
    if entry:
        entry["waiter"] = None
        entry["paused_at"] = now


def leave(state, owner):
    state["queue"] = [e for e in state["queue"] if not owners.same(e["owner"], owner)]


def prune(state, now, is_running):
    """もう待っていないものを外す。"""

    def waiting(entry):
        if not owners.is_alive(entry["owner"]):
            return False
        if entry["waiter"] is None:
            return now - entry["paused_at"] < KEEP_SECONDS
        return is_running(entry["waiter"])

    state["queue"] = [e for e in state["queue"] if waiting(e)]


def ahead(state, owner):
    """先に割り当てる相手の数。時間切れで離れている間は、後ろの人を待たせない。"""
    count = 0
    for entry in state["queue"]:
        if owners.same(entry["owner"], owner):
            break
        if entry["waiter"] is not None:
            count += 1
    return count
