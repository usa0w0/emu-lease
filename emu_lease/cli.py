import argparse
import sys
import time
import unicodedata

from . import config, owner, store
from .errors import LeaseError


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


def status_text(state, slots, now, is_alive=owner.is_alive):
    rows = [("台", "シリアル", "状態", "使用者", "確保から")]
    # 台数の設定を減らした後も、貸し出し中の台は見えるようにする
    numbers = set(range(1, slots + 1)) | {int(s) for s in state["leases"]}
    for slot in sorted(numbers):
        lease = state["leases"].get(str(slot))
        if lease is None:
            rows.append((str(slot), config.serial(slot), "空き", "-", "-"))
            continue
        who = lease["owner"]
        label = f"{who['name']} ({who['agent']}, PID {who['pid']})"
        if not is_alive(who):
            label += " ※セッションは終了済み"
        rows.append(
            (
                str(slot),
                config.serial(slot),
                "使用中",
                label,
                elapsed(now - lease["acquired_at"]),
            )
        )
    return table(rows)


def parser():
    p = argparse.ArgumentParser(
        prog="emu-lease", description="AAOS エミュレータをセッションに1台ずつ割り当てる"
    )
    commands = p.add_subparsers(dest="command", metavar="<コマンド>")
    commands.required = True
    commands.add_parser("acquire", help="1台確保し、シリアル番号を出す")
    commands.add_parser("release", help="自分の台を返却する")
    commands.add_parser("status", help="各台の空きと使用者を一覧にする")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        home = config.home_dir()
        slots = config.load(home)["slots"]
        records = store.Store(home)
        if args.command == "acquire":
            print(config.serial(store.acquire(records, slots, owner.find())))
        elif args.command == "release":
            slot = store.release(records, owner.find())
            print(f"{config.serial(slot)} を返却しました")
        else:
            with records.transaction() as state:
                pass
            print(status_text(state, slots, time.time()))
    except LeaseError as e:
        print(f"emu-lease: {e}", file=sys.stderr)
        return e.exit_code
    return 0
