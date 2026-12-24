"""貸し出しの記録と、エミュレータの起動・停止を組み合わせる。"""

import os
import signal
import subprocess
import time

from . import config as configs
from . import owner as owners
from . import store as stores
from .emulator import Emulator, port_in_use, running
from .errors import LeaseError


class Service:
    def __init__(self, home, config):
        self.config = config
        self.store = stores.Store(home)
        self.emulator = Emulator(config, home)

    def acquire(self, owner):
        avd = self.emulator.avd()
        with self.store.transaction() as state:
            slot = stores.reserve(
                state,
                self.config["slots"],
                owner,
                time.time(),
                unavailable=lambda s: port_in_use(configs.port(s)),
            )
        try:
            self._start(slot, owner, avd)
        except LeaseError:
            self._give_back(slot, owner)
            raise
        return slot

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
                    process = self.emulator.launch(slot, avd, window=False)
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

    def run(self, owner, command):
        me = {"pid": os.getpid(), "started": owners.start_time(os.getpid())}
        with self.store.transaction() as state:
            slot = stores.held_slot(state, owner)
            lease = state["leases"][str(slot)]
            if not lease.get("emulator") or not running(lease["emulator"]):
                raise LeaseError(
                    "確保している台が動いていません。emu-lease acquire で起動し直してください"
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
