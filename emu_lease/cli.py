import argparse
import sys
import time
import unicodedata

from . import config, owner, queue, store
from .emulator import port_in_use, running
from .errors import LeaseError
from .service import Service


def width(text):
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def table(rows):
    widths = [max(width(row[i]) for row in rows) for i in range(len(rows[0]))]
    return "\n".join(
        "  ".join(c + " " * (w - width(c)) for c, w in zip(row, widths)).rstrip()
        for row in rows
    )


def elapsed(seconds):
    minutes = max(0, int(seconds // 60))
    if minutes < 60:
        return f"{minutes}分"
    return f"{minutes // 60}時間{minutes % 60}分"


def owner_label(who):
    if owner.is_user(who):
        return who["name"]
    return f"{who['name']} ({who['agent']}, PID {who['pid']})"


def lease_row(slot, lease, now, is_alive, is_running):
    who = lease["owner"]
    label = owner_label(who)
    if not is_alive(who):
        label += " ※セッションは終了済み"
    if who["agent"] == "reclaim":
        status = "返却中"
    elif not lease.get("emulator"):
        status = "準備中"
    elif is_running(lease["emulator"]):
        status = "使用中"
    else:
        status = "使用中（停止）"
    used = lease.get("last_used_at")
    return (
        str(slot),
        config.serial(slot),
        status,
        label,
        elapsed(now - lease["acquired_at"]),
        "-" if used is None else elapsed(now - used) + "前",
    )


def status_text(
    state, slots, now, is_alive=owner.is_alive, is_running=running, in_use=port_in_use
):
    rows = [("台", "シリアル", "状態", "使用者", "確保から", "最後の使用")]
    # 台数の設定を減らした後も、貸し出し中の台は見えるようにする
    numbers = set(range(1, slots + 1)) | {int(s) for s in state["leases"]}
    for slot in sorted(numbers):
        lease = state["leases"].get(str(slot))
        if lease is not None:
            rows.append(lease_row(slot, lease, now, is_alive, is_running))
        else:
            status = "管理外" if in_use(config.port(slot)) else "空き"
            rows.append((str(slot), config.serial(slot), status, "-", "-", "-"))
    lines = [table(rows)]
    if state["queue"]:
        lines += ["", "空き待ち"]
    for number, entry in enumerate(state["queue"], 1):
        note = "" if entry["waiter"] else " ※中断中"
        waited = elapsed(now - entry["since"])
        lines.append(f"{number}. {owner_label(entry['owner'])} {waited}{note}")
    return "\n".join(lines)


def seconds(text):
    value = float(text)
    if not 0 <= value < float("inf"):
        raise ValueError
    return value


def notify(message):
    print(f"emu-lease: {message}", file=sys.stderr, flush=True)


def parser():
    p = argparse.ArgumentParser(
        prog="emu-lease", description="AAOS エミュレータをセッションに1台ずつ割り当てる"
    )
    commands = p.add_subparsers(dest="command", metavar="<コマンド>")
    commands.required = True
    acquire = commands.add_parser(
        "acquire", help="1台確保して起動し、シリアル番号を出す。空きがなければ待つ"
    )
    acquire.add_argument(
        "--timeout", type=seconds, metavar="<秒>", help="空きを待つ時間。省略すると空くまで待つ"
    )
    acquire.add_argument(
        "--user", action="store_true", help="ユーザーが手で操作する台を、画面を出して確保する"
    )
    release = commands.add_parser("release", help="自分の台を止めて返却する")
    release.add_argument(
        "slot",
        type=int,
        nargs="?",
        metavar="<台の番号>",
        help="番号の台を、使用者によらず返却する。ユーザーの確保を返す時などに使う",
    )
    commands.add_parser("status", help="各台の空きと使用者を一覧にする")
    view = commands.add_parser("view", help="動いている台の画面を、見るだけの窓で開く")
    view.add_argument("slot", type=int, metavar="<台の番号>")
    run = commands.add_parser("run", help="自分の台に向けてコマンドを実行する")
    run.add_argument(
        "--user", action="store_true", help="ユーザーの台（acquire --user）に向けて実行する"
    )
    run.add_argument("argv", nargs=argparse.REMAINDER, metavar="-- <コマンド>")
    return p


def main(argv=None):
    p = parser()
    args = p.parse_args(argv)
    try:
        home = config.home_dir()
        settings = config.load(home)
        if args.command == "status":
            with store.Store(home).transaction() as state:
                queue.prune(state, time.time(), running)
            print(status_text(state, settings["slots"], time.time()))
            return 0
        if args.command == "view":
            return Service(home, settings).view(args.slot)
        service = Service(home, settings)
        if args.command == "release" and args.slot is not None:
            print(f"{config.serial(service.release_slot(args.slot))} を返却しました")
            return 0
        by_user = args.command in ("acquire", "run") and args.user
        who = owner.USER if by_user else owner.find()
        if args.command == "acquire":
            print(config.serial(service.acquire(who, args.timeout, notify)))
        elif args.command == "release":
            print(f"{config.serial(service.release(who))} を返却しました")
        else:
            command = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
            if not command:
                p.error("run の後に、実行するコマンドを書いてください")
            return service.run(who, command)
    except LeaseError as e:
        notify(e)
        return e.exit_code
    except KeyboardInterrupt:
        return 130
    return 0
