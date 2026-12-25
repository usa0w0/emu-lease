import json
import multiprocessing
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from emu_lease import cli, config, owner, reclaim, store
from emu_lease.errors import LeaseError

BIN = Path(__file__).resolve().parent.parent / "bin" / "emu-lease"


def who(pid, started="Fri Dec 25 00:00:00 2026", name="repo"):
    return {"agent": "claude", "pid": pid, "started": started, "name": name}


def reserve(records, slots, owner, **kwargs):
    with records.transaction() as state:
        return store.reserve(state, slots, owner, 0, **kwargs)


def compete(home, pid, barrier, results):
    barrier.wait()
    results.put(reserve(store.Store(Path(home)), 3, who(pid)))


class TempHome(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name) / "home"
        self.store = store.Store(self.home)


class LeaseTest(TempHome):
    def test_each_owner_gets_a_different_slot(self):
        self.assertEqual(reserve(self.store, 2, who(10)), 1)
        self.assertEqual(reserve(self.store, 2, who(11)), 2)
        self.assertIsNone(reserve(self.store, 2, who(12)))

    def test_acquire_again_returns_the_same_slot(self):
        reserve(self.store, 2, who(10))
        self.assertEqual(reserve(self.store, 2, who(10)), 1)
        self.assertEqual(reserve(self.store, 2, who(11)), 2)

    def test_reused_pid_is_a_different_owner(self):
        reserve(self.store, 2, who(10))
        self.assertEqual(reserve(self.store, 2, who(10, started="later")), 2)

    def test_unavailable_slot_is_skipped(self):
        got = reserve(self.store, 2, who(10), unavailable=lambda slot: slot == 1)
        self.assertEqual(got, 2)

    def test_simultaneous_acquires_never_share_a_slot(self):
        context = multiprocessing.get_context("spawn")
        barrier, results = context.Barrier(12), context.Queue()
        processes = [
            context.Process(target=compete, args=(str(self.home), pid, barrier, results))
            for pid in range(100, 112)
        ]
        for p in processes:
            p.start()
        got = [results.get(timeout=30) for _ in processes]
        for p in processes:
            p.join()
        self.assertEqual(sorted(s for s in got if s), [1, 2, 3])
        self.assertEqual(got.count(None), 9)

    def test_broken_state_is_an_error_and_is_kept(self):
        self.home.mkdir()
        for text in ("{", "[]", "{}", '{"leases": []}', '{"leases": {}, "queue": 1}'):
            self.store.path.write_text(text)
            with self.assertRaises(LeaseError):
                reserve(self.store, 2, who(10))
            self.assertEqual(self.store.path.read_text(), text)

    def test_failed_transaction_does_not_save(self):
        with self.assertRaises(RuntimeError):
            with self.store.transaction() as state:
                state["leases"]["1"] = {}
                raise RuntimeError
        with self.store.transaction() as state:
            self.assertEqual(state, {"leases": {}, "queue": []})


class OwnerTest(unittest.TestCase):
    TABLE = {
        50: {"comm": "/bin/zsh", "args": "/bin/zsh -c x", "ppid": "40", "lstart": "a"},
        40: {"comm": "copilot", "args": "copilot -p x", "ppid": "30", "lstart": "b"},
        30: {"comm": "/x/claude", "args": "claude", "ppid": "1", "lstart": "c"},
        20: {"comm": "zsh", "args": "zsh", "ppid": "1", "lstart": "d"},
    }

    def ps(self, pid, column):
        return self.TABLE.get(pid, {}).get(column, "")

    def find(self, pid, environ=None):
        return owner.find(ps=self.ps, pid=pid, environ=environ or {}, cwd="/dev/app")

    def test_nearest_agent_is_the_owner(self):
        self.assertEqual(
            self.find(50), {"agent": "copilot", "pid": 40, "started": "b", "name": "app"}
        )
        self.assertEqual(self.find(30)["agent"], "claude")

    def test_name_comes_from_orca_worktree(self):
        found = self.find(50, {"ORCA_WORKTREE_ID": "id::/work/feature-x"})
        self.assertEqual(found["name"], "feature-x")

    def test_outside_a_session_is_an_error(self):
        with self.assertRaises(LeaseError):
            self.find(20)

    def test_agents_installed_with_npm(self):
        path = "/lib/node_modules/@github/copilot/index.js"
        self.assertEqual(owner.agent_kind("node", f"node {path}"), "copilot")
        self.assertEqual(owner.agent_kind("node", "node /usr/bin/claude -p"), "claude")
        self.assertIsNone(owner.agent_kind("node", "node server.js claude"))
        self.assertIsNone(owner.agent_kind("vim", "vim claude"))

    def test_is_alive_uses_the_start_time(self):
        me = os.getpid()
        self.assertTrue(owner.is_alive(who(me, started=owner.start_time(me))))
        self.assertFalse(owner.is_alive(who(me, started="other")))
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        self.assertFalse(owner.is_alive(who(child.pid)))


class ReclaimTest(unittest.TestCase):
    NOW = 100000

    def reason(self, who_, idle, used_minutes_ago, emulator=True, **lease):
        lease.update(owner=who_, acquired_at=0, emulator={"up": emulator})
        lease["last_used_at"] = self.NOW - used_minutes_ago * 60
        return reclaim.reason(
            lease,
            self.NOW,
            config.DEFAULTS,
            lambda process: process["up"],
            lambda: None if idle is None else idle * 60,
        )

    def setUp(self):
        patch = mock.patch.object(owner, "start_time", lambda pid: {1: "a"}.get(pid, ""))
        patch.start()
        self.addCleanup(patch.stop)
        self.session = who(1, started="a")

    def test_ended_session(self):
        self.assertIn("終了", self.reason(who(2), 0, 0))

    def test_session_needs_both_kinds_of_idleness(self):
        self.assertIn("30 分", self.reason(self.session, 31, 31))
        self.assertIsNone(self.reason(self.session, 29, 31))
        self.assertIsNone(self.reason(self.session, 31, 29))

    def test_session_with_a_running_command_is_in_use(self):
        self.assertIsNone(self.reason(self.session, 99, 99, runs=[{"up": True}]))
        self.assertIsNotNone(self.reason(self.session, 99, 99, runs=[{"up": False}]))

    def test_unknown_idle_time_is_in_use(self):
        self.assertIsNone(self.reason(self.session, None, 99))
        self.assertIsNone(self.reason(owner.USER, None, 99))

    def test_stopped_emulator(self):
        self.assertIsNone(self.reason(self.session, None, 29, emulator=False))
        self.assertIsNotNone(self.reason(self.session, None, 31, emulator=False))
        self.assertIn("閉じて", self.reason(owner.USER, None, 0, emulator=False))

    def test_user_with_a_running_command_is_in_use(self):
        self.assertIsNone(self.reason(owner.USER, 99, 99, runs=[{"up": True}]))

    def test_user(self):
        self.assertIsNone(self.reason(owner.USER, 59, 99))
        self.assertIsNone(self.reason(owner.USER, 99, 59))
        self.assertIn("60 分", self.reason(owner.USER, 61, 61))


class RunArgumentsTest(unittest.TestCase):
    def test_options_after_the_command_are_passed_through(self):
        for line, user, argv in (
            ("run -- adb --user 0", False, ["--", "adb", "--user", "0"]),
            ("run adb -s x", False, ["adb", "-s", "x"]),
            ("run --user -- ./gradlew :app:installProdDebug -Pa=b", True,
             ["--", "./gradlew", ":app:installProdDebug", "-Pa=b"]),
            ("run --user adb --user 0", True, ["adb", "--user", "0"]),
        ):
            args = cli.parser().parse_args(line.split())
            self.assertEqual((args.user, args.argv[-len(argv):]), (user, argv), line)


class ConfigTest(TempHome):
    def write(self, value):
        self.home.mkdir(exist_ok=True)
        (self.home / "config.json").write_text(json.dumps(value))

    def test_default_and_override(self):
        self.assertEqual(config.load(self.home)["slots"], 2)
        self.write({"slots": 3})
        self.assertEqual(config.load(self.home)["slots"], 3)

    def test_invalid_values(self):
        for value in ({"slots": 0}, {"slots": "2"}, {"slots": True}, {"slot": 2}, [], {"avd": 1}, {"boot_timeout": 0}, {"user_idle_minutes": "1"}, {"user_audio": 1}):
            self.write(value)
            with self.assertRaises(LeaseError):
                config.load(self.home)

    def test_serial(self):
        self.assertEqual(config.serial(1), "emulator-5554")
        self.assertEqual(config.serial(2), "emulator-5556")


class StatusTest(TempHome):
    def test_shows_each_kind_of_slot(self):
        def lease(pid, name, **extra):
            return {"owner": who(pid, name=name), "acquired_at": 0, **extra}

        state = {
            "leases": {
                "1": lease(10, "app", emulator={"pid": 1}, last_used_at=3600),
                "4": lease(11, "old", emulator={"pid": 2}),
                "5": lease(10, "new"),
            },
            "queue": [
                {"owner": who(12, name="next"), "since": 3780, "waiter": {"pid": 3}},
                {"owner": who(13, name="away"), "since": 3780, "waiter": None},
            ],
        }
        lines = cli.status_text(
            state,
            3,
            3900,
            is_alive=lambda o: o["pid"] == 10,
            is_running=lambda p: p["pid"] == 1,
            in_use=lambda port: port == config.port(3),
        ).splitlines()
        self.assertEqual(lines[6:8], ["", "空き待ち"])
        self.assertEqual(lines[8], "1. next (claude, PID 12) 2分")
        self.assertEqual(lines[9], "2. away (claude, PID 13) 2分 ※中断中")
        self.assertRegex(
            lines[1], r"^1 +emulator-5554 +使用中 +app \(claude, PID 10\) +1時間5分 +5分前$"
        )
        self.assertRegex(lines[2], r"^2 +emulator-5556 +空き")
        self.assertRegex(lines[3], r"^3 +emulator-5558 +管理外")
        self.assertRegex(lines[4], r"^4 .*使用中（停止） +old .*終了済み")
        self.assertRegex(lines[5], r"^5 .*準備中 +new")

    def test_command_runs_through_a_link(self):
        self.home.mkdir()
        link = self.home / "emu-lease"
        link.symlink_to(BIN)
        result = subprocess.run(
            [sys.executable, str(link), "status"],
            stdout=subprocess.PIPE,
            env=dict(os.environ, EMU_LEASE_HOME=str(self.home), PYTHONIOENCODING="utf-8"),
        )
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.decode("utf-8").count("emulator-"), 2)


if __name__ == "__main__":
    unittest.main()
