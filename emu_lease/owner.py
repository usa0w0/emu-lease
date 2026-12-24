"""コマンドを実行したエージェントのセッションを、親プロセスから見分ける。"""

import os
import subprocess

from .errors import LeaseError

AGENTS = ("claude", "copilot")
# npm で入れた場合は node のプロセスになるので、スクリプトのパスで見分ける
NODE_PACKAGES = {"@anthropic-ai/claude-code": "claude", "@github/copilot": "copilot"}


# 手で操作するユーザー。セッションに結び付けないので、プロセスは持たない
USER = {"agent": "user", "pid": 0, "started": "user", "name": "ユーザー"}


def _ps(pid, column):
    # 開始時刻の表記が、言語やタイムゾーンの設定で変わらないようにする
    env = dict(os.environ, LC_ALL="C", TZ="UTC")
    result = subprocess.run(
        ["ps", "-o", f"{column}=", "-p", str(pid)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    return result.stdout.decode("utf-8", "replace").strip()


def start_time(pid):
    """プロセスの開始時刻。プロセスがなければ空文字。"""
    return _ps(pid, "lstart")


def agent_kind(comm, args):
    name = os.path.basename(comm)
    if name in AGENTS:
        return name
    if name == "node":
        script = " ".join(args.split()[1:2])
        for package, kind in NODE_PACKAGES.items():
            if package in script:
                return kind
        if os.path.basename(script) in AGENTS:
            return os.path.basename(script)
    return None


def session_name(environ, cwd):
    worktree = environ.get("ORCA_WORKTREE_ID", "").partition("::")[2]
    return os.path.basename((worktree or cwd).rstrip("/")) or cwd


def find(ps=_ps, pid=None, environ=None, cwd=None):
    """いちばん近い祖先のエージェントを使用者として返す。"""
    pid = os.getppid() if pid is None else pid
    while pid > 1:
        kind = agent_kind(ps(pid, "comm"), ps(pid, "args"))
        if kind:
            return {
                "agent": kind,
                "pid": pid,
                "started": ps(pid, "lstart"),
                "name": session_name(
                    os.environ if environ is None else environ,
                    os.getcwd() if cwd is None else cwd,
                ),
            }
        parent = ps(pid, "ppid")
        if not parent:
            break
        pid = int(parent)
    raise LeaseError("Claude Code か GitHub Copilot のセッションの中で実行してください")


def same(a, b):
    return (a["pid"], a["started"]) == (b["pid"], b["started"])


def is_user(owner):
    return same(owner, USER)


def is_alive(owner):
    if is_user(owner):
        return True
    return start_time(owner["pid"]) == owner["started"]
