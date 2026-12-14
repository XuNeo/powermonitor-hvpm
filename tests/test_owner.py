import queue
import threading
import time
import unittest
import uuid
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from powermonitor.device.hvpm import Batch
from powermonitor.recording.store import Store
from powermonitor.server.owner import Owner
from tests.test_core import rows


class Fake:
    def __init__(self, serial):
        self.serial = serial
        self._packets = queue.Queue()
        self.sampling = False
        self.t = 0
        self.segment = 0
        self.closed = False
        self.calls = []

    def connect(self):
        self.calls.append("connect")
        return self.status()

    def status(self):
        return {"serial": self.serial, "voltage_v": 3.8, "output_enabled": None}

    def start(self, offset=0, segment=0):
        self.calls.append("start")
        self.t = offset
        self.segment = segment
        self.sampling = True

    def stop(self):
        self.calls.append("stop")
        if self.sampling:
            self._packets.put("tail")
        self.sampling = False

    def read(self):
        if not self._packets.empty():
            self._packets.get()
        elif not self.sampling:
            return None
        time.sleep(0.005)
        data = rows(20, self.t, segment=self.segment)
        self.t += 0.004
        return Batch(data, b"", 0, calibrated=True, output_enabled=True)

    def configure(self, settings):
        self.calls.append("configure")
        return self.status()

    def close(self):
        self.closed = True


def wait(fn):
    end = time.monotonic() + 3
    while time.monotonic() < end:
        value = fn()
        if value:
            return value
        time.sleep(0.005)
    raise AssertionError("timeout")


class ConnectionTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(tmp.name)
        discovery = patch("powermonitor.server.owner.devices", return_value=[])
        self.scan = discovery.start()
        self.addCleanup(discovery.stop)
        self.factory = Mock(side_effect=Fake)

    def start(self, serial=None):
        owner = Owner(self.store, serial, self.factory)
        owner.start()
        self.addCleanup(owner.close)
        wait(lambda: owner.state()["state"] == "idle" or owner.state()["error"])
        return owner

    def reconnect(self, owner):
        client = str(uuid.uuid4())
        owner.claim(client)
        job = owner.submit(
            {
                "action": "connect",
                "session": owner.state()["session"],
                "request_id": str(uuid.uuid4()),
            },
            client,
        )
        wait(lambda: owner.jobs[job["id"]]["status"] in ("succeeded", "failed"))
        return owner.jobs[job["id"]]

    def test_default_connects_unique_device_without_sampling_or_output_changes(self):
        threads = []

        def discover():
            threads.append(threading.current_thread().name)
            return [{"serial": "36612"}]

        self.scan.side_effect = discover
        owner = self.start()
        self.factory.assert_called_once_with("36612")
        self.assertEqual(threads, ["hvpm-owner"])
        self.assertEqual(owner.state()["device"]["serial"], "36612")
        self.assertEqual(owner.instrument.calls, ["connect"])
        self.assertIsNone(owner.state()["record_id"])
        self.assertEqual(owner.state()["received"], 0)
        self.assertEqual(self.store.list(), [])

    def test_explicit_serial_skips_discovery(self):
        owner = self.start("36612")
        self.scan.assert_not_called()
        self.factory.assert_called_once_with("36612")
        self.assertEqual(owner.instrument.calls, ["connect"])

    def test_connect_queued_during_startup_does_not_hide_connected_device(self):
        entered, release = threading.Event(), threading.Event()

        def discover():
            entered.set()
            if not release.wait(3):
                raise OSError("test discovery timed out")
            return [{"serial": "36612"}]

        self.scan.side_effect = discover
        owner = Owner(self.store, factory=self.factory)
        owner.start()
        self.addCleanup(owner.close)
        self.addCleanup(release.set)
        self.assertTrue(entered.wait(3))
        client = str(uuid.uuid4())
        owner.claim(client)
        job = owner.submit(
            {
                "action": "connect",
                "session": owner.state()["session"],
                "request_id": str(uuid.uuid4()),
            },
            client,
        )
        release.set()
        wait(lambda: owner.jobs[job["id"]]["status"] == "failed")
        self.assertEqual(owner.state()["state"], "idle")
        self.assertEqual(owner.state()["device"]["serial"], "36612")
        self.assertIsNone(owner.state()["error"])
        self.assertEqual(owner.instrument.calls, ["connect"])

    def test_missing_device_keeps_history_available_and_can_retry(self):
        rid = self.store.create("history", {})
        self.store.finish(rid)
        owner = self.start()
        self.assertEqual(owner.state()["state"], "offline")
        self.assertIn("No HVPM", owner.state()["error"])
        self.factory.assert_not_called()
        self.assertEqual(self.store.metadata(rid)["name"], "history")
        self.scan.return_value = [{"serial": "36612"}]
        self.assertEqual(self.reconnect(owner)["status"], "succeeded")
        self.assertEqual(owner.state()["state"], "idle")
        self.assertIsNone(owner.state()["error"])
        self.assertEqual(owner.instrument.calls, ["connect"])

    def test_multiple_devices_require_serial_without_opening_either(self):
        self.scan.return_value = [{"serial": "36612"}, {"serial": "36613"}]
        owner = self.start()
        self.assertEqual(owner.state()["state"], "offline")
        self.assertIn("--serial", owner.state()["error"])
        self.factory.assert_not_called()

    def test_scan_failure_is_visible_and_retry_updates_error(self):
        self.scan.side_effect = OSError("USB access denied")
        owner = self.start()
        self.assertEqual(owner.state()["error"], "USB access denied")
        self.scan.side_effect = OSError("USB unavailable")
        self.assertEqual(self.reconnect(owner)["status"], "failed")
        self.assertEqual(owner.state()["error"], "USB unavailable")
        self.factory.assert_not_called()

    def test_failed_connection_closes_handle_and_retry_can_succeed(self):
        self.scan.return_value = [{"serial": "36612"}]
        failed = Fake("36612")
        failed.connect = Mock(side_effect=OSError("instrument busy"))
        self.factory.side_effect = [failed, Fake("36612")]
        owner = self.start()
        self.assertEqual(owner.state()["error"], "instrument busy")
        self.assertTrue(failed.closed)
        self.assertIsNone(owner.instrument)
        self.assertEqual(self.reconnect(owner)["status"], "succeeded")
        self.assertEqual(owner.instrument.calls, ["connect"])


class OwnerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.owner = Owner(Store(self.tmp.name), "mock", Fake)
        self.owner.start()
        self.addCleanup(self.owner.close)
        wait(lambda: self.owner.state()["state"] == "idle")
        self.cid = str(uuid.uuid4())
        self.owner.claim(self.cid)

    def request(self, action, **kw):
        return dict(
            action=action,
            request_id=str(uuid.uuid4()),
            session=self.owner.state()["session"],
            **kw,
        )

    def execute(self, body):
        job = self.owner.submit(body, self.cid)
        wait(
            lambda: (
                job["id"] in self.owner.jobs
                and self.owner.jobs[job["id"]]["status"] not in ("running", "queued")
            )
        )
        return self.owner.jobs[job["id"]]

    def test_pause_tail_finish_replay_and_no_output_writes(self):
        start = self.request("start", name="run")
        self.assertEqual(self.execute(start)["status"], "succeeded")
        rid = self.owner.state()["record_id"]
        wait(lambda: self.owner.state()["received"] > 50)
        pause = self.request("pause")
        self.assertEqual(self.execute(pause)["status"], "succeeded")
        state = self.owner.state()
        self.assertEqual(state["received"], state["committed"])
        before = state["received"]
        time.sleep(0.03)
        self.assertEqual(before, self.owner.state()["received"])
        self.assertEqual(self.owner.submit(start, self.cid)["status"], "succeeded")
        self.assertEqual(self.owner.instrument.calls.count("start"), 1)
        self.assertEqual(self.execute(self.request("resume"))["status"], "succeeded")
        wait(lambda: self.owner.state()["received"] > before)
        self.assertEqual(self.execute(self.request("finish"))["status"], "succeeded")
        self.assertEqual(self.owner.state()["state"], "idle")
        self.assertIsNone(self.owner.state()["record_id"])
        self.assertEqual(self.owner.store.metadata(rid)["status"], "complete")
        self.assertNotIn("configure", self.owner.instrument.calls)

    def test_stale_session_wrong_owner_and_invalid_state_do_not_touch_device(self):
        self.execute(self.request("start", name="run"))
        before = list(self.owner.instrument.calls)
        for request, client in [
            (self.request("configure", settings={"voltage_v": 3.8}), self.cid),
            (dict(self.request("pause"), session="old"), self.cid),
            (self.request("pause"), "wrong"),
        ]:
            with self.assertRaises(RuntimeError):
                self.owner.submit(request, client)
        self.assertEqual(self.owner.instrument.calls, before)

    def test_takeover_keeps_sampling_and_revokes_old_writer(self):
        self.execute(self.request("start", name="takeover"))
        before = self.owner.state()
        calls = list(self.owner.instrument.calls)
        other = str(uuid.uuid4())
        with self.assertRaisesRegex(RuntimeError, "another browser"):
            self.owner.claim(other)
        self.assertEqual(self.owner.claim(other, takeover=True), {"owner": other})
        self.assertEqual(self.owner.claim(other, takeover=True), {"owner": other})
        for release in (False, True):
            with self.assertRaises(RuntimeError):
                self.owner.claim(self.cid, release=release)
        with self.assertRaisesRegex(RuntimeError, "claim control"):
            self.owner.submit(self.request("pause"), self.cid)
        wait(lambda: self.owner.state()["received"] > before["received"])
        after = self.owner.state()
        self.assertEqual(after["state"], "measuring")
        self.assertEqual(after["record_id"], before["record_id"])
        self.assertEqual(after["device"]["voltage_v"], 3.8)
        self.assertEqual(self.owner.instrument.calls, calls)
        self.cid = other
        self.assertEqual(self.execute(self.request("pause"))["status"], "succeeded")
        self.assertEqual(self.owner.claim(other, release=True), {"owner": None})

    def test_takeover_does_not_cancel_or_overlap_accepted_operation(self):
        entered, complete = threading.Event(), threading.Event()
        self.addCleanup(complete.set)
        configure = self.owner.instrument.configure

        def blocked(settings):
            entered.set()
            if not complete.wait(3):
                raise AssertionError("operation was not released")
            return configure(settings)

        with patch.object(self.owner.instrument, "configure", side_effect=blocked):
            request = self.request("configure", settings={"voltage_v": 3.8})
            job = self.owner.submit(request, self.cid)
            self.assertTrue(entered.wait(1))
            other = str(uuid.uuid4())
            self.owner.claim(other, takeover=True)
            self.assertEqual(self.owner.state()["jobs"][-1]["status"], "running")
            with self.assertRaisesRegex(RuntimeError, "another operation"):
                self.owner.submit(self.request("start", name="blocked"), other)
            with self.assertRaisesRegex(RuntimeError, "claim control"):
                self.owner.submit(request, self.cid)
            with self.assertRaisesRegex(RuntimeError, "current operation"):
                self.owner.claim(other, release=True)
            complete.set()
            wait(lambda: self.owner.jobs[job["id"]]["status"] == "succeeded")
        self.assertEqual(self.owner.instrument.calls.count("configure"), 1)
        self.assertEqual(self.owner.state()["control_owner"], other)

    def test_invalid_takeover_does_not_change_owner(self):
        for options in (
            {"takeover": "true"},
            {"takeover": 1},
            {"release": None},
            {"takeover": True, "release": True},
        ):
            with self.subTest(options=options), self.assertRaises(ValueError):
                self.owner.claim(str(uuid.uuid4()), **options)
        self.assertEqual(self.owner.state()["control_owner"], self.cid)

    def test_lost_set_ack_enters_error_and_blocks_resume(self):
        self.owner.instrument.configure = lambda _: (_ for _ in ()).throw(OSError("lost ack"))
        self.assertEqual(
            self.execute(self.request("configure", settings={"voltage_v": 3.8}))["status"],
            "failed",
        )
        self.assertEqual(self.owner.state()["state"], "error")
        with self.assertRaises(RuntimeError):
            self.owner.submit(self.request("start", name="bad"), self.cid)

    def test_disk_error_is_not_reported_as_complete(self):
        with patch.object(self.owner.store, "append", side_effect=OSError("disk full")):
            self.execute(self.request("start", name="fault"))
            wait(lambda: self.owner.state()["state"] == "error")
            rid = self.owner.state()["record_id"]
            self.assertEqual(self.execute(self.request("finish"))["status"], "failed")
            self.assertEqual(self.owner.state()["record_id"], rid)
            self.assertEqual(self.owner.store.metadata(rid)["status"], "recording")
