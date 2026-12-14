"""CLI tests use fake instruments, never the connected load."""

import importlib.util
import io
import json
import signal
import unittest
from collections import deque
from contextlib import redirect_stderr, redirect_stdout
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from powermonitor import cli
from powermonitor._vendor import pymonsoon
from powermonitor.device.hvpm import Batch, Instrument
from powermonitor.live import monitor, waveform
from powermonitor.server.app import create_app
from tests.test_core import rows


class CommandTests(unittest.TestCase):
    def setUp(self):
        discovery = patch("powermonitor.server.owner.devices", return_value=[])
        discovery.start()
        self.addCleanup(discovery.stop)

    def invoke(self, args, instrument=None, found=None):
        out, err = io.StringIO(), io.StringIO()
        with (
            patch.object(
                cli,
                "devices",
                return_value=found
                if found is not None
                else [{"serial": "36612", "product": "HVPM"}],
            ) as scan,
            patch.object(cli, "Instrument", return_value=instrument or Mock()) as factory,
            redirect_stdout(out),
            redirect_stderr(err),
        ):
            try:
                code = cli.main(args)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue(), factory, scan

    def test_scan_and_status_json(self):
        code, out, _, factory, _ = self.invoke(["scan", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["devices"][0]["serial"], "36612")
        factory.assert_not_called()
        device = Mock()
        device.connect.side_effect = lambda: (print("SDK diagnostic"), {"voltage_v": 4.0})[1]
        code, out, err, factory, _ = self.invoke(["status", "--json"], device)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out), {"voltage_v": 4.0})
        self.assertIn("SDK diagnostic", err)
        factory.assert_called_once_with("36612")
        device.configure.assert_not_called()
        device.start.assert_not_called()
        device.close.assert_called_once()

    def test_output_no_prompt_or_prior_off_and_shared_bound(self):
        for args, voltage in [
            (["on", "--voltage", "4.2"], 4.2),
            (["on", "--voltage", "0.8"], 0.8),
            (["off"], 0),
        ]:
            device = Mock()
            device.connect.return_value = {"voltage_v": 3.8}
            device.configure.return_value = {"voltage_v": voltage}
            code, out, _, _, scan = self.invoke(
                ["output", *args, "--serial", "36612", "--json"], device
            )
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["voltage_v"], voltage)
            device.configure.assert_called_once_with({"voltage_v": voltage})
            device.close.assert_called_once()
            scan.assert_not_called()
        for voltage in ["4.21", "4.200001", "13.5", "nan", "inf", "0", "-1", "0.79", "4.195"]:
            code, _, _, factory, scan = self.invoke(["output", "on", "--voltage", voltage])
            self.assertEqual(code, 2, voltage)
            factory.assert_not_called()
            scan.assert_not_called()

    def test_real_adapter_allows_change_without_prior_off(self):
        device = Instrument("mock")
        device.mon = Mock()
        device.status = Mock(return_value={"voltage_v": 4.2})
        self.assertEqual(device.configure({"voltage_v": 4.2}), {"voltage_v": 4.2})
        device.mon.setVout.assert_called_once_with(4.2)

    def test_removed_commands_and_options_never_open_usb(self):
        for args in (
            ["capture"],
            ["info"],
            ["stats"],
            ["export"],
            ["devices"],
            ["--demo"],
            ["--open", "old.pmcap"],
            ["--screenshot", "x.png"],
            ["live", "--backend", "simulator"],
            ["output", "on"],
        ):
            code, _, _, factory, scan = self.invoke(args)
            self.assertEqual(code, 2, args)
            factory.assert_not_called()
            scan.assert_not_called()

    def test_missing_or_ambiguous_device_and_errors(self):
        for found in ([], [{"serial": "1"}, {"serial": "2"}]):
            code, _, err, factory, _ = self.invoke(["status"], found=found)
            self.assertEqual(code, 1)
            self.assertIn("exactly one", err)
            factory.assert_not_called()
        device = Mock()
        device.connect.side_effect = OSError("USB busy")
        code, _, err, _, _ = self.invoke(["status", "--serial", "36612"], device)
        self.assertEqual(code, 1)
        self.assertIn("USB busy", err)
        device.close.assert_called_once()
        device = Mock()
        device.configure.side_effect = OSError("lost reply")
        code, _, err, _, _ = self.invoke(["output", "off"], device)
        self.assertEqual(code, 1)
        self.assertIn("lost reply", err)
        device.configure.assert_called_once()
        device.close.assert_called_once()

    def test_live_dispatch_and_validation(self):
        with patch("powermonitor.live.monitor", return_value=0) as run:
            device = Mock()
            code, _, _, _, _ = self.invoke(
                [
                    "live",
                    "--serial",
                    "36612",
                    "--interval",
                    ".1",
                    "--seconds",
                    "1",
                    "--plain",
                    "--json",
                ],
                device,
            )
            self.assertEqual(code, 0)
            run.assert_called_once_with(device, 0.1, 1, True, True)
            device.close.assert_called_once()
        for option in ("--interval", "--seconds"):
            for value in ("0", "-1", "nan", "inf"):
                code, _, _, factory, _ = self.invoke(["live", option, value])
                self.assertEqual(code, 2)
                factory.assert_not_called()

    def test_serve_dispatch_and_no_usb_without_serial(self):
        with (
            TemporaryDirectory() as tmp,
            patch("powermonitor.server.run.serve", return_value=0) as serve,
        ):
            code, _, _, factory, scan = self.invoke(
                ["serve", "--host", "0.0.0.0", "--port", "8081", "--no-auth", "--data-dir", tmp]
            )
            self.assertEqual(code, 0)
            args = serve.call_args.args[0]
            self.assertIsNone(args.serial)
            self.assertEqual(str(args.data_dir), tmp)
            self.assertEqual(args.port, 8081)
            self.assertTrue(args.no_auth)
            factory.assert_not_called()
            scan.assert_not_called()
        for port in ("0", "65536"):
            code, _, _, factory, _ = self.invoke(["serve", "--port", port])
            self.assertEqual(code, 2)
            factory.assert_not_called()

    def test_serve_disables_request_noise_without_silencing_diagnostics(self):
        with (
            TemporaryDirectory() as tmp,
            patch("powermonitor.server.app.create_app", return_value=object()) as create,
            patch("uvicorn.run") as run,
            redirect_stderr(io.StringIO()) as log,
        ):
            self.assertEqual(cli.main(["serve", "--data-dir", tmp, "--no-auth"]), 0)
        self.assertIs(run.call_args.kwargs["access_log"], False)
        self.assertNotIn("log_level", run.call_args.kwargs)
        self.assertNotIn("log_config", run.call_args.kwargs)
        self.assertEqual(run.call_args.args[0], create.return_value)
        self.assertIn("data directory:", log.getvalue())
        self.assertIn("WARNING authentication disabled", log.getvalue())

    def test_web_output_uses_same_42v_validation(self):
        with TemporaryDirectory() as tmp, TestClient(create_app(tmp)) as client:
            payload = {"action": "configure", "settings": {"voltage_v": 4.21}}
            payload.update(
                session=client.get("/api/state").json()["session"],
                request_id="00000000-0000-4000-8000-000000000001",
            )
            response = client.post("/api/actions", json=payload)
            self.assertEqual(response.status_code, 400)
            self.assertIn("4.2", response.json()["detail"])
            payload["settings"]["voltage_v"] = 4.2
            response = client.post("/api/actions", json=payload)
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.json()["detail"], "claim control first")

    def test_private_sdk_only_no_desktop_dependencies(self):
        self.assertEqual(pymonsoon.SDK_REVISION, "1afab10eac4468bd54f0f2256a9ed870eb5346c4")
        for name in ("Monsoon", "PySide6", "pyqtgraph"):
            self.assertIsNone(importlib.util.find_spec(name), name)


class LiveTests(unittest.TestCase):
    def test_json_reduces_real_batch_and_keeps_stdout_clean(self):
        device = Mock(serial="mock")
        device.start.side_effect = lambda: print("SDK starting")
        device.read.return_value = Batch(rows(20, current=0.003), b"", 0, gaps=1)
        out, err = io.StringIO(), io.StringIO()
        old = signal.getsignal(signal.SIGINT)
        with redirect_stdout(out), redirect_stderr(err):
            self.assertEqual(monitor(device, 0.001, 0.004, machine=True), 0)
        samples = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertTrue(samples)
        for row in samples:
            self.assertAlmostEqual(row["current_a"], 0.003)
            self.assertAlmostEqual(row["mean_current_a"], 0.003)
            self.assertTrue(row["quality_warning"])
        self.assertIn("SDK starting", err.getvalue())
        device.stop.assert_called_once()
        device.configure.assert_not_called()
        self.assertEqual(signal.getsignal(signal.SIGINT), old)

    def test_idle_fault_and_start_failure_stop_without_changing_output(self):
        for stage in ("empty", "fault", "start"):
            device = Mock(serial="mock")
            if stage == "empty":
                device.read.return_value = None
            elif stage == "fault":
                device.read.return_value = Batch(rows(0), b"", 0, fault=True)
            else:
                device.start.side_effect = OSError("start reply missing")
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                if stage == "empty":
                    self.assertEqual(monitor(device, 0.001, 0.005), 0)
                else:
                    with self.assertRaises(OSError):
                        monitor(device, 0.001, 0.005)
            device.stop.assert_called_once()
            device.configure.assert_not_called()

    def test_sigint_and_terminal_screen_are_restored(self):
        device = Mock(serial="mock")

        def receive():
            signal.getsignal(signal.SIGINT)(signal.SIGINT, None)
            return Batch(rows(20), b"", 0)

        device.read.side_effect = receive
        old = signal.getsignal(signal.SIGINT)
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            self.assertEqual(monitor(device, 0.001), 0)
        self.assertEqual(signal.getsignal(signal.SIGINT), old)
        device.stop.assert_called_once()
        history = deque([(0, 1), (0.2, 2), (0.4, float("nan")), (0.6, 3)])
        plot = waveform(history, 80, 24)
        self.assertTrue(any("*" in line for line in plot))
        self.assertIn("Time:", plot[-1])

    def test_tty_waveform_and_screen_cleanup(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True

        device = Mock(serial="mock")
        device.read.return_value = Batch(rows(20), b"", 0)
        terminal = Terminal()
        with redirect_stdout(terminal), redirect_stderr(io.StringIO()):
            self.assertEqual(monitor(device, 0.001, 0.004), 0)
        text = terminal.getvalue()
        self.assertIn("\033[?1049h", text)
        self.assertIn("Time:", text)
        self.assertTrue(text.endswith("\033[?1049l"))
        device.stop.assert_called_once()
