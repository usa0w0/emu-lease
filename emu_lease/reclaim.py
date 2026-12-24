"""返し忘れの判定。"""

from . import owner as owners


def reason(lease, now, config, is_running, idle_seconds):
    """返却してよい理由。使用中か、判断できない時は None。"""
    who = lease["owner"]
    if not owners.is_alive(who):
        return "使っていたセッションが終了している"
    process = lease.get("emulator")
    stopped = process is not None and not is_running(process)
    if owners.is_user(who):
        if stopped:
            return "ユーザーがエミュレータを閉じている"
        minutes = config["user_idle_minutes"]
    else:
        if any(is_running(run) for run in lease.get("runs", [])):
            return None
        minutes = config["session_idle_minutes"]
    limit = minutes * 60
    if now - lease.get("last_used_at", lease["acquired_at"]) < limit:
        return None
    if not stopped:
        idle = idle_seconds()
        if idle is None or idle < limit:
            return None
    return f"{minutes:g} 分以上使われていない"
