import json
import os
import random
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from emu_lease import config, emulator, owner, queue, service
from emu_lease.errors import LeaseError, NoFreeSlot
from emu_lease.service import Service

FAKE_SDK = Path(__file__).resolve().parent / "fake_sdk"


def who(pid):
    return {"agent": "claude", "pid": pid, "started": "x", "name": "repo"}


def free_ports():
    """実際のエミュレータや他のテストと重ならない、空いたポートの先頭を探す。

    OS が一時的に使う範囲（Linux は 32768 から）を避け、途中で取られないようにする。
    """
    while True:
        first = random.randrange(20000, 30000, 10)
        try:
            for port in range(first, first + 10):
                with socket.socket() as s:
                    s.bind(("127.0.0.1", port))
            return first
        except OSError:
            continue


class ServiceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        # PATH に本物の adb があると、偽の adb より先に使われるため、外しておく
        self.environ(PATH=os.pathsep.join([os.path.dirname(sys.executable), "/usr/bin", "/bin"]))
        patch = mock.patch.object(config, "FIRST_PORT", free_ports())
        patch.start()
        self.addCleanup(patch.stop)
        self.ended = set()
        patches = [
            mock.patch.object(owner, "is_alive", lambda o: o["pid"] not in self.ended),
            mock.patch.object(service, "POLL_SECONDS", 0.05),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.service = self.make()
        self.addCleanup(self.stop_all)

    def make(self, **settings):
        values = dict(config.DEFAULTS, sdk=str(FAKE_SDK), boot_timeout=20, **settings)
        return Service(self.home, values)

    def leases(self):
        with self.service.store.transaction() as state:
            return state["leases"]

    def stop_all(self):
        for lease in self.leases().values():
            if lease.get("emulator"):
                emulator.kill_group(lease["emulator"]["pid"], 9)

    def environ(self, **values):
        patch = mock.patch.dict(os.environ, values)
        patch.start()
        self.addCleanup(patch.stop)

    def run_output(self, who_, *command):
        out = self.home / "out"
        code = self.service.run(who_, ["/bin/sh", "-c", f'"$@" > {out}', "sh", *command])
        return code, out.read_text().strip()

    def test_acquire_starts_and_release_stops(self):
        self.assertEqual(self.service.acquire(who(1)), 1)
        process = self.leases()["1"]["emulator"]
        self.assertTrue(emulator.running(process))
        log = self.service.emulator.log_path(1).read_text()
        for option in ("-avd fake", "-read-only", "-no-window", "-crash-report-mode never"):
            self.assertIn(option, log)
        self.assertEqual(self.service.release(who(1)), 1)
        self.assertFalse(emulator.running(process))
        self.assertEqual(self.leases(), {})

    def test_commands_reach_only_the_own_emulator(self):
        self.service.acquire(who(1))
        self.service.acquire(who(2))
        for pid, slot in ((1, 1), (2, 2)):
            code, serial = self.run_output(who(pid), "adb", "get-serialno")
            self.assertEqual((code, serial), (0, config.serial(slot)))
        with self.assertRaises(NoFreeSlot):
            self.service.acquire(who(3), timeout=0)

    def test_acquire_again_restarts_a_dead_emulator(self):
        self.service.acquire(who(1))
        first = self.leases()["1"]["emulator"]
        self.assertEqual(self.service.acquire(who(1)), 1)
        self.assertEqual(self.leases()["1"]["emulator"], first)
        self.service.emulator.stop(1, first)
        with self.assertRaises(LeaseError):
            self.service.run(who(1), ["true"])
        self.assertEqual(self.service.acquire(who(1)), 1)
        self.assertNotEqual(self.leases()["1"]["emulator"], first)

    def test_parallel_acquires_of_one_owner_start_one_emulator(self):
        results = []
        threads = [
            threading.Thread(target=lambda: results.append(self.make().acquire(who(1))))
            for _ in range(4)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results, [1, 1, 1, 1])
        self.assertEqual(self.service.emulator.log_path(1).read_text().count("args:"), 1)

    def test_failed_boot_gives_the_slot_back(self):
        self.environ(FAKE_BOOT="crash")
        with self.assertRaisesRegex(LeaseError, "boom"):
            self.service.acquire(who(1))
        self.assertEqual(self.leases(), {})
        self.environ(FAKE_BOOT="avd-in-use")
        with self.assertRaisesRegex(LeaseError, "普通に起動されている"):
            self.service.acquire(who(1))
        self.assertEqual(self.leases(), {})
        self.environ(FAKE_BOOT="never")
        self.service.config["boot_timeout"] = 1.5
        with self.assertRaisesRegex(LeaseError, "時間内"):
            self.service.acquire(who(1))
        self.assertEqual(self.leases(), {})
        self.assertFalse(emulator.port_in_use(config.port(1)))

    def test_emulator_that_ignores_kill_is_terminated(self):
        self.environ(FAKE_BOOT="stubborn")
        self.service.acquire(who(1))
        process = self.leases()["1"]["emulator"]
        with mock.patch.object(emulator, "EXIT_WAIT", 1):
            self.service.release(who(1))
        self.assertFalse(emulator.running(process))

    def test_stop_signal_to_an_already_ended_process_is_ignored(self):
        child = subprocess.Popen(["true"], start_new_session=True)
        time.sleep(0.5)
        emulator.kill_group(child.pid, 15)
        child.wait()
        emulator.kill_group(child.pid, 15)

    def test_unmanaged_emulator_is_neither_leased_nor_stopped(self):
        with socket.socket() as other:
            other.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            other.bind(("127.0.0.1", config.port(1)))
            other.listen()
            self.assertEqual(self.service.acquire(who(1)), 2)
            with self.assertRaises(NoFreeSlot):
                self.service.acquire(who(2), timeout=0)

    def wait_in_background(self, pid):
        """別のスレッドで空きを待ち、列に入ったことを確かめてから戻る。"""
        result, joined = [], threading.Event()

        def wait():
            try:
                acquired = self.make().acquire(who(pid), notify=lambda _: joined.set())
                result.append(acquired)
            except LeaseError as e:
                result.append(e)

        thread = threading.Thread(target=wait, daemon=True)
        thread.start()
        self.assertTrue(joined.wait(10))
        return thread, result

    def queue(self):
        with self.service.store.transaction() as state:
            return [e["owner"]["pid"] for e in state["queue"]]

    def fill(self):
        self.service.acquire(who(1))
        self.service.acquire(who(2))

    def test_waiting_sessions_get_slots_in_order(self):
        self.fill()
        first, first_result = self.wait_in_background(3)
        second, second_result = self.wait_in_background(4)
        self.assertEqual(self.queue(), [3, 4])
        self.service.release(who(2))
        first.join(20)
        self.assertEqual(first_result, [2])
        self.assertEqual((second_result, self.queue()), ([], [4]))
        self.service.release(who(1))
        second.join(20)
        self.assertEqual((second_result, self.queue()), ([1], []))

    def test_newcomer_does_not_overtake_the_queue(self):
        self.fill()
        with self.service.store.transaction() as state:
            queue.join(state, who(3), service._this_process(), 0)
        self.service.release(who(1))
        with self.assertRaisesRegex(NoFreeSlot, "2 番目"):
            self.service.acquire(who(4), timeout=0)

    def test_timeout_keeps_the_place_without_blocking_others(self):
        self.fill()
        for pid in (3, 4):
            with self.assertRaises(NoFreeSlot):
                self.service.acquire(who(pid), timeout=0.1)
        self.assertEqual(self.queue(), [3, 4])
        waiting, result = self.wait_in_background(3)
        self.assertEqual(self.queue(), [3, 4])
        self.service.release(who(1))
        waiting.join(20)
        self.assertEqual(result, [1])
        self.service.release(who(2))
        self.assertEqual(self.service.acquire(who(5), timeout=0), 2)
        self.assertEqual(self.queue(), [4])

    def test_those_no_longer_waiting_are_removed(self):
        gone = {"pid": 99999999, "started": "x"}
        with self.service.store.transaction() as state:
            queue.join(state, who(1), gone, 0)
            queue.join(state, who(2), service._this_process(), 0)
            queue.join(state, who(3), service._this_process(), 0)
            for pid, paused in ((4, 0), (5, 500)):
                queue.join(state, who(pid), None, 0)
                queue.pause(state, who(pid), paused)
            self.ended.add(2)
            queue.prune(state, 700, emulator.running)
        self.assertEqual(self.queue(), [3, 5])

    def test_leftover_process_of_an_ended_session_takes_nothing(self):
        self.fill()
        waiting, result = self.wait_in_background(3)
        self.ended.add(3)
        waiting.join(10)
        self.assertRegex(str(result[0]), "セッションが終了")
        self.service.release(who(1))
        self.assertEqual(self.service.acquire(who(4), timeout=0), 1)

    def test_forgotten_slot_is_returned_only_on_demand(self):
        self.fill()
        forgotten = self.leases()["1"]["emulator"]
        self.ended.add(1)
        with self.service.store.transaction() as state:
            queue.prune(state, 0, emulator.running)
        self.assertEqual(sorted(self.leases()), ["1", "2"])
        self.assertTrue(emulator.running(forgotten))
        messages = []
        got = self.service.acquire(who(3), timeout=0, notify=messages.append)
        self.assertEqual(got, 1)
        self.assertRegex(messages[0], "^1 番の台（repo）を自動で返却します: .*終了")
        self.assertFalse(emulator.running(forgotten))
        self.assertNotEqual(self.leases()["1"]["emulator"], forgotten)
        self.assertEqual(self.leases()["2"]["owner"], who(2))

    def test_idle_session_loses_the_slot_and_cannot_run(self):
        self.fill()
        self.service.config["session_idle_minutes"] = 0.001
        with self.service.store.transaction() as state:
            state["leases"]["2"]["runs"] = [service._this_process()]
        with mock.patch.object(emulator.Emulator, "idle_seconds", lambda *_: 5):
            threading.Event().wait(0.1)
            self.assertEqual(self.service.acquire(who(3), timeout=0), 1)
        marker = self.home / "marker"
        with self.assertRaisesRegex(LeaseError, "自動で返却"):
            self.service.run(who(1), ["touch", str(marker)])
        self.assertFalse(marker.exists())

    def test_slot_used_during_the_judgement_is_kept(self):
        self.fill()

        def reason(lease, *_):
            if lease["owner"]["pid"] != 1:
                return None
            self.service.run(who(1), ["true"])
            return "x"

        with mock.patch.object(service.reclaim, "reason", reason):
            with self.assertRaises(NoFreeSlot):
                self.service.acquire(who(3), timeout=0)
        self.assertEqual(self.leases()["1"]["owner"], who(1))

    def test_interrupted_reclaim_is_finished_by_the_next_one(self):
        self.fill()
        self.ended.update({1, 777})
        me = {"pid": 777, "started": "x"}
        with mock.patch.object(Service, "_give_back", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.service._reclaim_one(me, lambda _: None)
        self.assertEqual(self.leases()["1"]["owner"]["agent"], "reclaim")
        self.assertEqual(self.service.acquire(who(3), timeout=0), 1)

    def test_user_slot_has_a_window_and_is_released_by_number(self):
        self.assertEqual(self.service.acquire(owner.USER), 1)
        self.assertEqual(self.service.acquire(owner.USER), 1)
        log = self.service.emulator.log_path(1).read_text()
        self.assertNotIn("-no-window", log)
        self.assertIn("-no-audio", log)
        self.assertEqual(self.service.acquire(who(1)), 2)
        with self.assertRaises(NoFreeSlot):
            self.service.acquire(who(2), timeout=0)
        self.assertEqual(self.service.release_slot(1), 1)
        with self.assertRaisesRegex(LeaseError, "貸し出されていません"):
            self.service.release_slot(1)
        self.assertEqual(self.service.acquire(who(2), timeout=0), 1)

    def test_user_commands_reach_only_the_user_slot(self):
        self.service.acquire(who(1))
        with self.assertRaisesRegex(LeaseError, "acquire --user"):
            self.service.run(owner.USER, ["true"])
        self.service.acquire(owner.USER)
        code, serial = self.run_output(owner.USER, "adb", "get-serialno")
        self.assertEqual((code, serial), (0, config.serial(2)))
        self.assertIn("last_used_at", self.leases()["2"])

    def test_audio_is_only_for_the_user_slot(self):
        self.service.config["user_audio"] = True
        self.service.acquire(owner.USER)
        self.service.acquire(who(1))
        self.assertNotIn("-no-audio", self.service.emulator.log_path(1).read_text())
        self.assertIn("-no-audio", self.service.emulator.log_path(2).read_text())

    def test_idle_seconds_reads_the_last_touch(self):
        self.assertIsNone(self.service.emulator.idle_seconds(1))
        self.service.acquire(who(1))
        self.assertEqual(self.service.emulator.idle_seconds(1), 2.54)

    def test_run_needs_a_lease(self):
        marker = self.home / "marker"
        with self.assertRaisesRegex(LeaseError, "確保している台はありません"):
            self.service.run(who(1), ["touch", str(marker)])
        self.assertFalse(marker.exists())

    def test_run_returns_the_exit_code_and_records_use(self):
        self.service.acquire(who(1))
        state = self.home / "state.json"
        code, seen = self.run_output(who(1), "cat", str(state))
        self.assertEqual(code, 0)
        self.assertEqual(len(json.loads(seen)["leases"]["1"]["runs"]), 1)
        self.assertEqual(self.service.run(who(1), ["/bin/sh", "-c", "exit 7"]), 7)
        self.assertEqual(self.service.run(who(1), ["/bin/sh", "-c", "kill -9 $$"]), 137)
        with self.assertRaisesRegex(LeaseError, "見つかりません"):
            self.service.run(who(1), ["no-such-command"])
        lease = self.leases()["1"]
        self.assertEqual(lease["runs"], [])
        self.assertGreater(lease["last_used_at"], lease["acquired_at"])

    def test_view_is_read_only_and_needs_a_running_slot(self):
        with self.assertRaisesRegex(LeaseError, "動いていません"):
            self.service.view(1)
        self.service.acquire(who(1))
        tools = self.home / "tools"
        tools.mkdir()
        fake = tools / "scrcpy"
        fake.write_text(f'#!/bin/sh\necho "$@" > {self.home}/scrcpy.args\n')
        fake.chmod(0o755)
        with mock.patch.dict(os.environ, PATH=f"{tools}:{os.environ['PATH']}"):
            self.assertEqual(self.service.view(1), 0)
        args = (self.home / "scrcpy.args").read_text()
        self.assertIn(f"-s {config.serial(1)} --no-control", args)

    def test_avd_must_be_unambiguous(self):
        self.environ(FAKE_AVDS="a,b")
        with self.assertRaisesRegex(LeaseError, "a, b"):
            self.service.acquire(who(1))
        self.assertEqual((self.leases(), self.queue()), ({}, []))
        self.assertEqual(self.make(avd="b").emulator.avd(), "b")

    def test_sdk_lookup(self):
        settings = dict(config.DEFAULTS)
        found = emulator.find_sdk(settings, {"ANDROID_HOME": str(FAKE_SDK)})
        self.assertEqual(found, FAKE_SDK)
        with self.assertRaises(LeaseError):
            emulator.find_sdk(dict(settings, sdk=str(self.home)))


if __name__ == "__main__":
    unittest.main()
