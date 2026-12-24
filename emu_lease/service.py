"""貸し出しの記録と、エミュレータの起動・停止を組み合わせる。"""

import os
import signal
import subprocess
import time

from . import config as configs
from . import owner as owners
from . import queue as queues
from . import reclaim
from . import store as stores
from .emulator import Emulator, port_in_use, running
from .errors import LeaseError, NoFreeSlot

POLL_SECONDS = 1
# 待っている間に、返し忘れを判定し直す間隔
RECLAIM_SECONDS = 30


def _this_process():
    return {"pid": os.getpid(), "started": owners.start_time(os.getpid())}


class Service:
    def __init__(self, home, config):
        self.config = config
        self.store = stores.Store(home)
        self.emulator = Emulator(config, home)

    def acquire(self, owner, timeout=None, notify=lambda message: None):
        avd = self.emulator.avd()
        slot = self._wait_for_slot(owner, timeout, notify)
        try:
            self._start(slot, owner, avd)
        except LeaseError:
            self._give_back(slot, owner)
            raise
        return slot

    def _wait_for_slot(self, owner, timeout, notify):
        me = _this_process()
        deadline = None if timeout is None else time.monotonic() + timeout
        told = None
        next_reclaim = 0
        while True:
            # セッションが終わった後まで、残されたプロセスが台を取らないようにする
            if not owners.is_alive(owner):
                raise LeaseError("待っている間に、セッションが終了しました")
            with self.store.transaction() as state:
                now = time.time()
                queues.prune(state, now, running)
                queues.join(state, owner, me, now)
                ahead = queues.ahead(state, owner)
                slot = stores.slot_of(state, owner)
                if slot is None and ahead == 0:
                    slot = stores.reserve(
                        state,
                        self.config["slots"],
                        owner,
                        now,
                        unavailable=lambda s: port_in_use(configs.port(s)),
                    )
                if slot is not None:
                    queues.leave(state, owner)
                    return slot
            if ahead == 0 and time.monotonic() >= next_reclaim:
                if self._reclaim_one(me, notify):
                    continue
                next_reclaim = time.monotonic() + RECLAIM_SECONDS
            if deadline is not None and time.monotonic() >= deadline:
                with self.store.transaction() as state:
                    queues.pause(state, owner, time.time())
                break
            if ahead != told:
                notify(f"空きを待っています（{ahead + 1} 番目）")
                told = ahead
            pause = POLL_SECONDS
            if deadline is not None:
                pause = min(pause, max(0, deadline - time.monotonic()))
            time.sleep(pause)
        raise NoFreeSlot(
            f"時間内に台が空きませんでした（{ahead + 1} 番目）。"
            f"{queues.KEEP_SECONDS // 60} 分以内にもう一度実行すると、続きから待ちます"
        )

    def _reclaim_one(self, me, notify):
        """返し忘れの台を1台だけ返却する。返却したら True。"""
        with self.store.transaction() as state:
            leases = state["leases"]
        for key, lease in sorted(leases.items(), key=lambda item: int(item[0])):
            slot = int(key)
            why = reclaim.reason(
                lease,
                time.time(),
                self.config,
                running,
                lambda: self.emulator.idle_seconds(slot),
            )
            if why is None:
                continue
            holder = dict(me, agent="reclaim", name="自動返却")
            with self.store.transaction() as state:
                # 判定している間に使われたり、返却されたりしていたら、やめる
                if state["leases"].get(key) != lease:
                    continue
                # 持ち主を替えると、元のセッションの run はここから先エラーになる。
                # 途中で中断されても、持ち主の終了とみなされて次の判定で返却される
                state["leases"][key] = {
                    "owner": holder,
                    "acquired_at": time.time(),
                    "emulator": lease.get("emulator"),
                }
            notify(f"{slot} 番の台（{lease['owner']['name']}）を自動で返却します: {why}")
            self._give_back(slot, holder)
            return True
        return False

    def _start(self, slot, owner, avd):
        with self.store.slot_lock(slot):
            with self.store.transaction() as state:
                lease = self._own_lease(state, slot, owner)
                process = lease.get("emulator")
                if process is None or not running(process):
                    if port_in_use(configs.port(slot)):
                        raise LeaseError(
                            f"{configs.serial(slot)} のポートを、管理外のエミュレータが使っています"
                        )
                    process = self.emulator.launch(slot, avd, window=owners.is_user(owner))
                    # ここで記録しておけば、途中で中断されても後から止められる
                    lease["emulator"] = process
            self.emulator.wait_boot(slot, process)

    @staticmethod
    def _own_lease(state, slot, owner):
        lease = state["leases"].get(str(slot))
        if lease is None or not owners.same(lease["owner"], owner):
            raise LeaseError("起動を待つ間に、台の確保が解除されました")
        return lease

    def _give_back(self, slot, owner):
        """自分の確保である時だけ、止めてから記録を消す。"""
        with self.store.slot_lock(slot):
            with self.store.transaction() as state:
                lease = state["leases"].get(str(slot))
            if lease is None or not owners.same(lease["owner"], owner):
                return
            if lease.get("emulator"):
                self.emulator.stop(slot, lease["emulator"])
            with self.store.transaction() as state:
                del state["leases"][str(slot)]

    def release(self, owner):
        with self.store.transaction() as state:
            slot = stores.held_slot(state, owner)
        self._give_back(slot, owner)
        return slot

    def release_slot(self, slot):
        """持ち主によらず、番号で返却する。"""
        with self.store.transaction() as state:
            lease = state["leases"].get(str(slot))
        if lease is None:
            raise LeaseError(f"{slot} 番の台は貸し出されていません")
        self._give_back(slot, lease["owner"])
        return slot

    def run(self, owner, command):
        me = _this_process()
        with self.store.transaction() as state:
            slot = stores.held_slot(state, owner)
            lease = state["leases"][str(slot)]
            if not lease.get("emulator") or not running(lease["emulator"]):
                again = "acquire --user" if owners.is_user(owner) else "acquire"
                raise LeaseError(
                    f"確保している台が動いていません。emu-lease {again} で起動し直してください"
                )
            lease["last_used_at"] = time.time()
            lease["runs"] = [r for r in lease.get("runs", []) if running(r)] + [me]
        try:
            return self._run(slot, command)
        finally:
            with self.store.transaction() as state:
                lease = state["leases"].get(str(slot))
                if lease and owners.same(lease["owner"], owner):
                    lease["last_used_at"] = time.time()
                    lease["runs"] = [r for r in lease.get("runs", []) if r != me]

    def _run(self, slot, command):
        env = dict(os.environ, ANDROID_SERIAL=configs.serial(slot))
        # adb に PATH が通っていなくても使えるようにする
        env["PATH"] = os.pathsep.join(
            [env.get("PATH", os.defpath), str(self.emulator.sdk / "platform-tools")]
        )
        # 端末からの Ctrl-C は子にも届く。記録を直すため、自分は子の終了を待つ
        previous = signal.signal(signal.SIGINT, lambda *_: None)
        child = None
        try:
            child = subprocess.Popen(command, env=env)
            signal.signal(signal.SIGTERM, lambda *_: child.terminate())
            code = child.wait()
        except FileNotFoundError:
            raise LeaseError(f"コマンドが見つかりません: {command[0]}")
        except PermissionError:
            raise LeaseError(f"コマンドを実行できません: {command[0]}")
        finally:
            signal.signal(signal.SIGINT, previous)
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
        return code if code >= 0 else 128 - code

    def view(self, slot):
        with self.store.transaction() as state:
            lease = state["leases"].get(str(slot))
        if not lease or not lease.get("emulator") or not running(lease["emulator"]):
            raise LeaseError(f"{slot} 番の台は動いていません")
        return self.emulator.view(slot)
