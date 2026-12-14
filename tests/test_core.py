import math
import struct
import unittest
import uuid
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import numpy as np
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from powermonitor._vendor.pymonsoon import HVPM
from powermonitor._vendor.pymonsoon import Operations as op
from powermonitor.device.hvpm import Batch, Decoder, Instrument, Protocol, validate_settings
from powermonitor.recording.store import Store
from powermonitor.server.app import create_app


def rows(n=1000, start=0, current=0.001, segment=0):
    data = np.zeros((n, 9))
    data[:, 0] = start + np.arange(n) / 5000
    data[:, 1] = segment
    data[:, 2] = current
    data[:, 4] = np.nan
    data[:, 5] = 4
    data[:, 7] = data[:, 2] * 4
    return data


class SafetyTests(unittest.TestCase):
    def test_output_bound_before_any_io(self):
        m = Instrument("test")
        m.mon = Mock()
        for v in (
            4.200001,
            4.21,
            10,
            13.5,
            -1,
            0.5,
            float("nan"),
            float("inf"),
            True,
            "4",
            10**400,
        ):
            with self.subTest(v=repr(v)[:20]), self.assertRaises(ValueError):
                m.configure({"voltage_v": v})
        m.mon.setVout.assert_not_called()
        for v in (0, 0.8, 3.7, 4, 4.1, 4.2):
            self.assertEqual(validate_settings({"voltage_v": v})["voltage_v"], v)
        with self.assertRaises(ValueError):
            validate_settings({"voltage_v": 3.999})

    def test_sampling_rejects_all_configuration_before_sdk(self):
        m = Instrument("test")
        m.mon = Mock()
        m.sampling = True
        with self.assertRaises(RuntimeError):
            m.configure({"voltage_v": 4})
        m.mon.setVout.assert_not_called()

    def test_read_error_does_not_stop_or_reset(self):
        p = Protocol()
        p.DEVICE = Mock()
        p.DEVICE.ctrl_transfer.return_value = b"\xfe\xff\xff\xff"
        with self.assertRaises(OSError):
            p.getValue(1, 4)
        self.assertEqual(p.DEVICE.ctrl_transfer.call_count, 1)
        p.DEVICE.reset.assert_not_called()

    def test_close_never_resets_usb(self):
        m = Instrument("test")
        m.protocol.DEVICE = Mock()
        with patch("usb.util.dispose_resources") as dispose:
            m.close()
        dispose.assert_called_once_with(m.protocol.DEVICE)
        m.protocol.DEVICE.reset.assert_not_called()

    def test_start_lost_ack_remains_stoppable(self):
        m = Instrument("test")
        m.status = Mock(return_value={"voltage_mode": 0})
        m.mon = Mock()
        m.mon.StartSampling.side_effect = OSError("lost acknowledgement")
        m._context = Mock()
        m._context.Queue.return_value.get.return_value = ("ready", None)
        m._context.Process.return_value.is_alive.return_value = False
        with patch("powermonitor.device.hvpm.Decoder"), patch("usb.util.release_interface"):
            with self.assertRaises(OSError):
                m.start()
        self.assertTrue(m.sampling)
        m._context.Queue.return_value.get.return_value = ("end", None)
        m.stop()
        m.mon.stopSampling.assert_called_once()


class DecoderTests(unittest.TestCase):
    def setUp(self):
        self.mon = HVPM.Monsoon()
        p = self.mon.statusPacket = op.statusPacket()
        for prefix in ("main", "usb", "aux"):
            setattr(p, prefix + "FineScale", 1000)
            setattr(p, prefix + "CoarseScale", 1000)
        p.mainFineZeroOffset = p.mainCoarseZeroOffset = 0
        p.usbFineZeroOffset = p.usbCoarseZeroOffset = 0
        self.decoder = Decoder(self.mon)
        self.seq = 0

    def packet(self, typ, code=200, dropped=0):
        values = [code] * 6 + [16000, 20000, 0, typ]
        b = struct.pack("<HBB", dropped, self.seq, 1) + struct.pack(">8H2B", *values)
        self.seq = (self.seq + 1) % 16
        return self.decoder.packet(b, 123)

    def calibrate(self):
        for _ in range(5):
            self.packet(op.SampleType.ZeroCal, 100)
        for _ in range(5):
            self.packet(op.SampleType.refCal, 1100)

    def test_sdk_formula_calibration_slots_and_no_synthetic_voltage(self):
        b = self.packet(op.SampleType.Measurement)
        self.assertEqual(b.uncalibrated, 1)
        self.calibrate()
        self.packet(op.SampleType.Measurement, 200)
        data = self.decoder.flush()
        self.assertEqual(data.shape, (1, 9))
        self.assertAlmostEqual(data[0, 0], 11 / 5000)
        self.assertAlmostEqual(data[0, 2], 0.0001)
        self.assertEqual(data[0, 5], 4)
        self.assertAlmostEqual(data[0, 7], 0.0004)
        self.assertTrue(math.isnan(data[0, 4]))

    def test_drop_counter_wrap_and_sequence_fault_start_new_segment(self):
        self.calibrate()
        self.decoder.previous_drop = 65534
        b = self.packet(op.SampleType.Measurement, dropped=1)
        self.assertEqual(b.dropped, 3)
        a = self.decoder.flush()[0]
        self.seq = (self.seq + 2) % 16
        b = self.packet(op.SampleType.Measurement, dropped=1)
        z = self.decoder.flush()[0]
        self.assertEqual(b.gaps, 1)
        self.assertGreater(z[1], a[1])
        self.assertGreater(z[0], a[0])

    def test_short_and_invalid_packets_fail(self):
        for raw in (b"", b"123", b"\0\0\0\4", b"\0\0\0\3" + b"\0" * 18):
            with self.assertRaises(OSError):
                self.decoder.packet(raw, 0)


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.s = Store(self.tmp.name)
        self.r = self.s.create("test", {})

    def test_rolling_keeps_full_samples_and_charge_units(self):
        self.s.append(self.r, Batch(rows(), b"raw", 1))
        result = self.s.query(self.r, 0, 10, fields=[], rolling=True)
        s = result["stats"]
        self.assertEqual(s["count"], 1000)
        self.assertTrue(s["warming"])
        self.assertEqual(s["window_s"], 10)
        self.assertAlmostEqual(s["covered_s"], 0.2)
        self.assertAlmostEqual(s["charge_mah"], 0.001 * 0.2 / 3.6)
        self.assertAlmostEqual(s["energy_mwh"], 0.004 * 0.2 / 3.6)
        self.assertEqual(result["latest"]["main_v"], 4)
        self.s.append(self.r, Batch(rows(1000, 0.2, 0.003), b"more", 1))
        s = self.s.query(self.r, 0, 0.1, fields=[], rolling=True)["stats"]
        self.assertEqual(s["count"], 500)
        self.assertAlmostEqual(s["metrics"]["main_a"]["mean"], 0.003)
        self.assertEqual(self.s.metadata(self.r)["records"], 2000)

    def test_gap_not_integrated_roi_halfopen_std_correct(self):
        a = rows(100)
        b = rows(100, 1, 0.002, 1)
        self.s.append(self.r, Batch(np.vstack([a, b]), b"", 0, dropped=3, gaps=1))
        s = self.s.query(self.r, 0, 2, fields=[])["stats"]
        self.assertFalse(s["complete"])
        self.assertEqual(s["covered_s"], 0.04)
        self.assertAlmostEqual(s["charge_mah"], (0.001 + 0.002) * 0.02 / 3.6)
        self.assertAlmostEqual(s["metrics"]["main_a"]["std"], 0.0005)
        self.assertEqual(self.s.query(self.r, 1, 1.01, fields=[])["stats"]["count"], 50)

    def test_waveform_bounded_preserves_peaks_and_raw_count(self):
        a = rows(50000)
        a[20001, 2] = 3
        a[:, 7] = a[:, 2] * 4
        self.s.append(self.r, Batch(a, b"", 0))
        result = self.s.query(self.r, 0, 10, pixels=80, fields=["main_a"])
        self.assertLessEqual(len(result["series"]["main_a"]["points"]), 160)
        self.assertEqual(
            max(y for _, y in result["series"]["main_a"]["points"] if y is not None), 3
        )
        self.assertEqual(result["stats"]["count"], 50000)

    def test_finish_reopen_export_and_recovery(self):
        self.s.append(self.r, Batch(rows(10), b"packets", 1))
        self.s.finish(self.r)
        reopened = Store(self.tmp.name)
        self.assertEqual(reopened.list()[0]["status"], "complete")
        self.assertEqual(len("".join(reopened.csv(self.r)).splitlines()), 11)
        self.assertNotIn("nan", "".join(reopened.csv(self.r)))
        with self.assertRaises(RuntimeError):
            self.s.append(self.r, Batch(rows(1, 0.1), b"", 0))
        other = reopened.create("interrupted", {})
        reopened.recover()
        self.assertEqual(reopened.metadata(other)["status"], "interrupted")

    def test_invalid_ranges_ids_and_symlinks(self):
        for a, b in [(0, float("inf")), (0, 10**400), (1, 0), (-1, 1)]:
            with self.assertRaises(ValueError):
                self.s.query(self.r, a, b)
        with self.assertRaises(ValueError):
            self.s.path("../x")
        p = Path(self.tmp.name) / ("e" * 32 + ".sqlite")
        p.symlink_to(self.s.path(self.r))
        with self.assertRaises(FileNotFoundError):
            self.s.path("e" * 32)


class APITests(unittest.TestCase):
    def setUp(self):
        discovery = patch("powermonitor.server.owner.devices", return_value=[])
        discovery.start()
        self.addCleanup(discovery.stop)

    def test_takeover_requires_access_and_only_transfers_control(self):
        with (
            TemporaryDirectory() as tmp,
            TestClient(create_app(tmp, token="only-test")) as client,
        ):
            old, new = str(uuid.uuid4()), str(uuid.uuid4())
            request = {"client_id": new, "takeover": True}
            self.assertEqual(client.post("/api/control", json=request).status_code, 401)
            client.post("/api/login", json={"token": "only-test"})
            self.assertEqual(client.post("/api/control", json={"client_id": old}).status_code, 200)
            before = client.get("/api/state").json()
            self.assertEqual(
                client.post(
                    "/api/control", json=request, headers={"Origin": "http://foreign"}
                ).status_code,
                403,
            )
            for options in (
                {"takeover": "true"},
                {"takeover": 1},
                {"release": None},
                {"takeover": True, "release": True},
            ):
                self.assertEqual(
                    client.post("/api/control", json={"client_id": new, **options}).status_code,
                    400,
                )
            self.assertEqual(client.get("/api/state").json(), before)
            for _ in range(2):
                response = client.post("/api/control", json=request)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.json(), {"owner": new})
            self.assertEqual(client.get("/api/state").json(), dict(before, control_owner=new))
            self.assertEqual(
                client.post("/api/control", json={"client_id": old, "release": True}).status_code,
                409,
            )
            denied = client.post(
                "/api/actions",
                json={
                    "session": before["session"],
                    "action": "connect",
                    "request_id": str(uuid.uuid4()),
                },
                headers={"X-HVPM-Client": old},
            )
            self.assertEqual(denied.status_code, 409)
            self.assertEqual(denied.json()["detail"], "claim control first")
            self.assertEqual(
                client.post("/api/control", json={"client_id": new, "release": True}).json(),
                {"owner": None},
            )

    def test_no_auth_readonly_origin_control_and_voltage(self):
        with TemporaryDirectory() as tmp, TestClient(create_app(tmp)) as client:
            self.assertEqual(client.get("/api/state").status_code, 200)
            self.assertEqual(
                client.get("/api/state", headers={"Origin": "http://foreign"}).status_code,
                403,
            )
            with client.websocket_connect("/api/live") as ws:
                ws.send_json({})
                self.assertIn("error", ws.receive_json())
            request = {
                "session": client.get("/api/state").json()["session"],
                "request_id": str(uuid.uuid4()),
                "action": "configure",
                "settings": {"voltage_v": 4.21},
            }
            self.assertEqual(client.post("/api/actions", json=request).status_code, 400)
            request["settings"]["voltage_v"] = 3.8
            self.assertEqual(client.post("/api/actions", json=request).status_code, 409)
            cid = str(uuid.uuid4())
            self.assertEqual(client.post("/api/control", json={"client_id": cid}).status_code, 200)
            self.assertEqual(
                client.post("/api/control", json={"client_id": str(uuid.uuid4())}).status_code,
                409,
            )
            self.assertEqual(
                client.post(
                    "/api/actions", json=request, headers={"X-HVPM-Client": cid}
                ).status_code,
                409,
            )

    def test_auth_and_websocket_denied_without_key(self):
        with (
            TemporaryDirectory() as tmp,
            TestClient(create_app(tmp, token="only-test")) as client,
        ):
            self.assertEqual(client.get("/api/state").status_code, 401)
            with self.assertRaises(WebSocketDisconnect):
                with client.websocket_connect("/api/live"):
                    pass
            self.assertEqual(
                client.post("/api/login", json={"token": "only-test"}).status_code, 200
            )
            self.assertEqual(client.get("/api/state").status_code, 200)


class EdgeTests(unittest.TestCase):
    def setUp(self):
        discovery = patch("powermonitor.server.owner.devices", return_value=[])
        discovery.start()
        self.addCleanup(discovery.stop)

    def test_roi_partial_last_sample_never_overstates_coverage_or_energy(self):
        with TemporaryDirectory() as tmp:
            s = Store(tmp)
            r = s.create("fraction", {})
            s.append(r, Batch(rows(3), b"", 0))
            stats = s.query(r, 0, 0.00025, fields=[])["stats"]
            self.assertEqual(stats["count"], 2)
            self.assertAlmostEqual(stats["covered_s"], 0.00025)
            self.assertAlmostEqual(stats["charge_mah"], 0.001 * 0.00025 / 3.6)

    def test_invalid_rolling_flag_is_rejected(self):
        with TemporaryDirectory() as tmp, TestClient(create_app(tmp)) as client:
            r = client.app.state.owner.store.create("test", {})
            self.assertEqual(
                client.post(f"/api/records/{r}/view", json={"rolling": "false"}).status_code,
                400,
            )

    def test_device_lock_prevents_second_workbench_without_usb_reset(self):
        a, b = Instrument("999999999"), Instrument("999999999")
        with patch("usb.core.find") as find:
            dev = Mock()
            find.return_value = dev
            a.protocol.getValue = Mock(side_effect=[2, 0])
            a.status = Mock(return_value={})
            try:
                with patch("usb.util.claim_interface"):
                    a.connect()
                with self.assertRaises(RuntimeError):
                    b.connect()
                self.assertEqual(find.call_count, 1)
            finally:
                with patch("usb.util.dispose_resources"):
                    a.close()
                    b.close()
            dev.reset.assert_not_called()


if __name__ == "__main__":
    unittest.main()
