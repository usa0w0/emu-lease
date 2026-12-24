class LeaseError(Exception):
    """利用者にそのまま見せるエラー。"""

    exit_code = 1


class NoFreeSlot(LeaseError):
    """空いている台がない。時間を置けば成功しうるので、終了コードを分ける。"""

    exit_code = 75
