"""エミュレータの起動、停止、状態の確認。"""

import os
import re
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

from . import config as configs
from . import owner as owners
from .errors import LeaseError

SDK_CANDIDATES = (
    "~/Library/Android/sdk",
    "/opt/homebrew/share/android-commandlinetools",
    "/usr/local/share/android-commandlinetools",
)

# 止める合図を1つ送るごとに、終了を待つ秒数
EXIT_WAIT = 15


def find_sdk(config, environ=os.environ):
    if config["sdk"]:
        candidates = [config["sdk"]]
    else:
        candidates = [environ.get("ANDROID_HOME"), environ.get("ANDROID_SDK_ROOT")]
        candidates += SDK_CANDIDATES
    for candidate in filter(None, candidates):
        path = Path(candidate).expanduser()
        if (path / "emulator/emulator").exists() and (path / "platform-tools/adb").exists():
            return path
    raise LeaseError(
        "emulator と adb の入った Android SDK が見つかりません。"
        "config.json の sdk に場所を書いてください"
    )


def port_in_use(port):
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", port)) == 0


class Emulator:
    def __init__(self, config, home):
        self.config = config
        self.home = home
        self.sdk = find_sdk(config)
        self.adb_path = str(self.sdk / "platform-tools/adb")
        self.path = str(self.sdk / "emulator/emulator")

    def adb(self, slot, *args, timeout=10):
        """adb の出力。失敗した時は None。"""
        try:
            result = subprocess.run(
                [self.adb_path, "-s", configs.serial(slot), *args],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return None
        if result.returncode != 0:
            return None
        return result.stdout.decode("utf-8", "replace").strip()

    def avd(self):
        if self.config["avd"]:
            return self.config["avd"]
        result = subprocess.run(
            [self.path, "-list-avds"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        )
        # 一覧に混ざるログの行（"INFO    | ..."）を除く
        names = [n for n in result.stdout.decode().splitlines() if n and "|" not in n]
        if len(names) == 1:
            return names[0]
        raise LeaseError(
            "使う AVD を config.json の avd に書いてください。"
            f"見つかった AVD: {', '.join(names) or 'なし'}"
        )

    def log_path(self, slot):
        return self.home / f"emulator-{slot}.log"

    def launch(self, slot, avd, window):
        """起動だけして、プロセスの情報を返す。起動の完了は wait_boot で待つ。"""
        command = [self.path, "-avd", avd, "-port", str(configs.port(slot))]
        command += ["-read-only", "-no-snapshot", "-no-boot-anim"]
        # 前回落ちていると、報告を送るか尋ねる窓が出て起動が止まるため、尋ねず送らない
        command += ["-crash-report-mode", "never"]
        if not window:
            command.append("-no-window")
        # マイクの使用が許可されていないと、音声の初期化で固まって落ちる
        if not (window and self.config["user_audio"]):
            command.append("-no-audio")
        env = dict(os.environ, ANDROID_HOME=str(self.sdk), ANDROID_SDK_ROOT=str(self.sdk))
        with open(self.log_path(slot), "wb") as log:
            # セッションのシェルが終わっても、エミュレータは動かし続ける
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                env=env,
                start_new_session=True,
            )
        # 終了は running() で見る。動かし続ける子を手放しても警告が出ないようにする
        process.returncode = 0
        return {"pid": process.pid, "started": owners.start_time(process.pid)}

    def wait_boot(self, slot, process):
        deadline = time.monotonic() + self.config["boot_timeout"]
        while time.monotonic() < deadline:
            if self.adb(slot, "shell", "getprop", "sys.boot_completed") == "1":
                return
            if not running(process):
                tail = self._log_tail(slot)
                if "Another emulator instance is running" in tail:
                    raise LeaseError(
                        "貸し出し用の AVD が普通に起動されているため、貸し出せません。"
                        f"そのエミュレータを閉じてから、やり直してください。{tail}"
                    )
                raise LeaseError(f"エミュレータが起動の途中で終了しました。{tail}")
            time.sleep(0.5)
        raise LeaseError(f"エミュレータの起動が時間内に終わりませんでした。{self._log_tail(slot)}")

    def idle_seconds(self, slot):
        """最後の画面操作からの秒数。分からなければ None。"""
        output = self.adb(slot, "shell", "dumpsys", "power") or ""
        found = re.findall(r"\blastUserActivityTime=\d+ \((\d+) ms ago\)", output)
        return min(map(int, found)) / 1000 if found else None

    def _log_tail(self, slot):
        lines = self.log_path(slot).read_text("utf-8", "replace").splitlines()[-5:]
        return "\n".join([f"ログ: {self.log_path(slot)}", *lines])

    def stop(self, slot, process):
        """止まったことを確かめてから戻る。"""
        if not running(process):
            return
        self.adb(slot, "emu", "kill")
        for sig in (signal.SIGTERM, signal.SIGKILL, None):
            if _wait_exit(process, EXIT_WAIT):
                return
            if sig is not None:
                kill_group(process["pid"], sig)
        raise LeaseError(f"エミュレータを止められませんでした（PID {process['pid']}）")

    def view(self, slot):
        scrcpy = shutil.which("scrcpy")
        if scrcpy is None:
            raise LeaseError("scrcpy が要ります。brew install scrcpy で入れてください")
        serial = configs.serial(slot)
        command = [scrcpy, "-s", serial, "--no-control", "--no-audio"]
        command += ["--window-title", f"{serial}（見るだけ）"]
        return subprocess.run(command, env=dict(os.environ, ADB=self.adb_path)).returncode


def kill_group(pid, sig):
    # launch でセッションを分けているので、PID がプロセスグループの番号になる
    try:
        os.killpg(pid, sig)
    except (ProcessLookupError, PermissionError):
        # macOS は、終了した直後のプロセスに対して PermissionError を返す。
        # 止まったかどうかは、呼び出し側が running() で確かめる
        pass


def _reap(pid):
    # 自分が起動したプロセスは、回収しないと終了後も残って見える
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass


def running(process):
    _reap(process["pid"])
    return bool(process["started"]) and owners.start_time(process["pid"]) == process["started"]


def _wait_exit(process, seconds):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if not running(process):
            return True
        time.sleep(0.2)
    return not running(process)
