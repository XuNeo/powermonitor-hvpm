"""One-owner HVPM adapter; never reset USB or restore output automatically."""

import fcntl
import math
import multiprocessing
import os
import queue
import struct
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import usb.core
import usb.util

from powermonitor._vendor.pymonsoon import HVPM, pmapi, sampleEngine
from powermonitor._vendor.pymonsoon import Operations as op

RATE = 5000
MAX_VOLTS = 4.2
# time_s, segment, main_a, usb_a, aux_a, main_v, usb_v, main_w, usb_w
COLUMNS = (
    "time_s",
    "segment",
    "main_a",
    "usb_a",
    "aux_a",
    "main_v",
    "usb_v",
    "main_w",
    "usb_w",
)


@dataclass
class Batch:
    rows: np.ndarray
    packets: bytes
    packet_count: int
    dropped: int = 0
    gaps: int = 0
    uncalibrated: int = 0
    calibrated: bool = False
    output_enabled: bool | None = None
    fault: bool = False


class Protocol(pmapi.USB_protocol):
    def getValue(self, operation, valueLength, signed=False):
        # SDK getValue can call stopSampling on errors. Reads must not mutate.
        data = bytes(
            self.DEVICE.ctrl_transfer(0xC0, op.Control_Codes.USB_SET_VALUE, 0, operation, 4, 1000)
        )
        if len(data) != 4 or data in (b"\xff" * 4, b"\xfe\xff\xff\xff"):
            raise OSError("HVPM status unavailable; no automatic reset performed")
        return int.from_bytes(data[:valueLength], "little", signed=signed)

    def closeDevice(self):
        usb.util.dispose_resources(self.DEVICE)


def devices():
    result = []
    for dev in usb.core.find(find_all=True, idVendor=0x2AB9, idProduct=1):
        try:
            result.append({"serial": str(dev.serial_number), "product": str(dev.product)})
        finally:
            usb.util.dispose_resources(dev)
    return result


def validate_settings(values):
    if not isinstance(values, dict) or not values:
        raise ValueError("settings must be a non-empty object")
    allowed = {"voltage_v", "startup_limit_a", "runtime_limit_a", "usb_mode"}
    if set(values) - allowed:
        raise ValueError("unknown output parameter")
    for key, value in values.items():
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or (abs(value) > 1000 or not math.isfinite(value))
        ):
            raise ValueError(f"{key} must be a finite number")
        if key == "voltage_v" and not (value == 0 or 0.8 <= value <= MAX_VOLTS):
            raise ValueError("voltage must be 0 (off), or 0.8 to 4.2 V")
        if key == "voltage_v" and abs(value * 100 - round(value * 100)) > 1e-7:
            raise ValueError("voltage step is 0.01 V")
        if key.endswith("_limit_a") and not 0 <= value <= 15:
            raise ValueError("current limit must be 0 to 15 A")
        if key == "usb_mode" and (type(value) is not int or value not in (0, 1, 2)):
            raise ValueError("USB mode must be 0, 1 or 2")
    return dict(values)


class Decoder:
    """Keep all packets; use SDK calibration and conversion without its I/O loop.

    Each observation occupies a nominal 200 us slot, including calibration.
    A sequence discontinuity starts a new segment: no integration across it.
    Time is reconstructed, not a hardware timestamp. Packet host times are saved.
    """

    def __init__(self, monsoon, offset=0.0, segment=0):
        self.engine = sampleEngine.SampleEngine(monsoon)
        self.engine.ConsoleOutput(False)
        for ch in range(6):
            self.engine.enableChannel(ch)
        self.engine._SampleEngine__granularity = 1
        self.engine._SampleEngine__startTriggerSet = True
        self.engine._SampleEngine__stopTriggerLevel = sampleEngine.triggers.SAMPLECOUNT_INFINITE
        self.engine._SampleEngine__sampleLimit = sampleEngine.triggers.SAMPLECOUNT_INFINITE
        self.tick = 0
        self.offset = offset
        self.segment = segment
        self.previous_seq = None
        self.previous_drop = 0
        self.ready = False
        self.last_measurement = False
        self.pending = []

    def packet(self, data, host_ns):
        raw = bytes(data)
        if len(raw) < 4 or raw[3] not in (1, 2, 3) or len(raw) < 4 + raw[3] * 18:
            raise OSError("malformed HVPM packet")
        count, flags, n = struct.unpack_from("<HBB", raw)
        dropped = (count - self.previous_drop) & 0xFFFF
        self.previous_drop = count
        seq = flags & 15
        gap = self.previous_seq is not None and seq != (self.previous_seq + 1) % 16
        self.previous_seq = seq
        if dropped or gap:
            self.segment += 1
            self.last_measurement = False
        self.tick += dropped
        swizzled = [count, flags, n]
        for i in range(n):
            sample = list(struct.unpack_from(">8H2B", raw, 4 + 18 * i))
            # HVPM Auxiliary ADC inputs are signed (official API table 2).
            sample[8], sample[9] = sample[9], sample[8]
            sample[4:6] = [x - 65536 if x >= 32768 else x for x in sample[4:6]]
            swizzled.extend(sample)
        result, uncalibrated = [], 0
        if flags & 0x10:
            rows = self.flush()
            self.segment += 1
            self.last_measurement = False
            self.tick += n
            return Batch(
                rows,
                struct.pack("<QH", host_ns, len(raw)) + raw,
                1,
                dropped,
                int(gap),
                0,
                self.ready,
                bool(flags & 0x20),
                True,
            )
        # SDK packet batching can apply later calibration to earlier samples.
        # Feed each observation in order, preserving the official formulas.
        for i in range(n):
            sample = swizzled[3 + 10 * i : 3 + 10 * (i + 1)]
            t = self.offset + self.tick / RATE
            self.tick += 1
            pkt = [count, flags, 1] + sample + [t]
            if sample[8] & 0x30 != op.SampleType.Measurement:
                result.extend(self.flush().tolist())
                self.engine._SampleEngine__processPacket([pkt])
                self.last_measurement = False
                continue
            self.ready = self.engine._SampleEngine__isCalibrated()
            if not self.ready:
                uncalibrated += 1
                self.last_measurement = False
                continue
            if not self.last_measurement:
                self.segment += 1
            self.last_measurement = True
            self.pending.append((sample + [t], self.segment))
            if len(self.pending) >= 256:
                result.extend(self.flush().tolist())
        rows = np.asarray(result, dtype="<f8").reshape((-1, len(COLUMNS)))
        packed = struct.pack("<QH", host_ns, len(raw)) + raw
        return Batch(
            rows,
            packed,
            1,
            dropped,
            int(gap),
            uncalibrated,
            self.ready,
            bool(flags & 0x20),
            bool(flags & 0x10),
        )

    def flush(self):
        if not self.pending:
            return np.empty((0, len(COLUMNS)))
        for prefix in ("main", "usb"):
            cal = getattr(self.engine, "_SampleEngine__" + prefix + "Cal")
            for coarse, suffix in ((True, "Coarse"), (False, "Fine")):
                zero = getattr(self.engine.monsoon.statusPacket, prefix + suffix + "ZeroOffset")
                if cal.getRefCal(coarse) - cal.getZeroCal(coarse) - zero == 0:
                    raise OSError(f"{prefix} calibration span is zero")
        self.engine._SampleEngine__vectorProcess([p[0] for p in self.pending])
        samples = self.engine.getSamples()
        if not all(len(s) == len(self.pending) for s in samples):
            raise OSError("SDK conversion returned inconsistent channels")
        a, u, aux = (np.array(samples[j], dtype=float) / 1000 for j in (1, 2, 3))
        v, uv = np.array(samples[4]), np.array(samples[5])
        # AUX needs external calibration, unlike factory-calibrated Main/USB.
        # Preserve its ADC packets but do not publish unverified physical values.
        aux[:] = np.nan
        rows = np.column_stack(
            (samples[0], [p[1] for p in self.pending], a, u, aux, v, uv, a * v, u * uv)
        )
        self.pending.clear()
        if not np.isfinite(rows[:, [0, 1, 2, 3, 5, 6, 7, 8]]).all():
            raise OSError("non-finite SDK measurement")
        return rows


def _usb_reader(serial, bundles, stop):
    """A separate interpreter owns USB reads; query/decoder GIL cannot stall it."""
    dev = None
    pending = []
    try:
        dev = usb.core.find(idVendor=0x2AB9, idProduct=1, serial_number=serial)
        if dev is None:
            raise OSError("HVPM disconnected")
        usb.util.claim_interface(dev, 0)
        bundles.put(("ready", None), timeout=1)
        while True:
            try:
                data = bytes(dev.read(0x81, 64, timeout=100))
            except usb.core.USBTimeoutError:
                if stop.is_set():
                    break
                continue
            pending.append((data, time.time_ns()))
            if len(pending) >= 64:
                bundles.put(("data", pending), timeout=0.5)
                pending = []
        if pending:
            bundles.put(("data", pending), timeout=1)
        bundles.put(("end", None), timeout=1)
    except Exception as exc:
        try:
            bundles.put(("error", str(exc)), timeout=1)
        except queue.Full:
            pass
    finally:
        if dev is not None:
            usb.util.dispose_resources(dev)


class Instrument:
    def __init__(self, serial):
        self.serial = str(serial)
        self.mon = HVPM.Monsoon()
        # Upstream statusPacket is a class-level mutable object.
        self.mon.statusPacket = op.statusPacket()
        self.protocol = Protocol()
        self.decoder = None
        self.sampling = False
        self._reader = None
        self._context = multiprocessing.get_context("spawn")
        self._stop = self._context.Event()
        self._bundles = None
        self._packets = queue.Queue(maxsize=20000)
        self._read_error = None
        self._device_lock = None
        self._last_packet = 0.0

    def connect(self):
        if not self.serial.isdecimal():
            raise ValueError("HVPM serial must contain digits only")
        lock_path = Path("/tmp") / f"hvpm-usb-{self.serial}.lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        self._device_lock = os.fdopen(fd, "a")
        try:
            fcntl.flock(self._device_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            self._device_lock.close()
            self._device_lock = None
            raise RuntimeError("another HVPM workbench owns this instrument") from None
        dev = usb.core.find(idVendor=0x2AB9, idProduct=1, serial_number=self.serial)
        if dev is None:
            raise OSError("HVPM not found")
        self.protocol.DEVICE = dev
        self.mon.Protocol = self.protocol
        if self.protocol.getValue(op.OpCodes.HardwareModel, 2) != 2:
            raise ValueError("selected instrument is not an HVPM")
        if self.protocol.getValue(op.OpCodes.getStartStatus, 1) & 0x80:
            raise RuntimeError("instrument is already sampling; stop its other owner first")
        # Do not set_configuration/reset: the connected load must stay powered.
        usb.util.claim_interface(dev, 0)
        return self.status()

    def status(self):
        if self.sampling:
            raise RuntimeError("status control transfers are unavailable while sampling")
        self.mon.fillStatusPacket()
        p = self.mon.statusPacket
        mode = self.mon.getVoltageChannel()
        return {
            "serial": self.serial,
            "model": "HVPM",
            "firmware": p.firmwareVersion,
            "voltage_v": self.protocol.getValue(op.OpCodes.setMainVoltage, 4) / 1048576,
            "startup_limit_a": p.powerupCurrentLimit,
            "runtime_limit_a": p.runtimeCurrentLimit,
            "usb_mode": p.usbPassthroughMode,
            "voltage_mode": mode,
            "output_enabled": None,
            "max_voltage_v": MAX_VOLTS,
            "sample_rate": RATE,
        }

    def configure(self, values):
        values = validate_settings(values)
        if self.sampling:
            raise RuntimeError("pause acquisition before changing output settings")
        methods = {
            "voltage_v": self.mon.setVout,
            "startup_limit_a": self.mon.setPowerUpCurrentLimit,
            "runtime_limit_a": self.mon.setRunTimeCurrentLimit,
            "usb_mode": self.mon.setUSBPassthroughMode,
        }
        for key, value in values.items():
            methods[key](value)
        return self.status()

    def start(self, offset=0.0, segment=0):
        if self.status()["voltage_mode"] != 0:
            raise RuntimeError(
                "unsupported voltage routing; Main/USB mapping required, not changed automatically"
            )
        self.decoder = Decoder(self.mon, offset, segment)
        self._stop.clear()
        self._read_error = None
        self._packets = queue.Queue(maxsize=20000)
        self._bundles = self._context.Queue(maxsize=256)
        usb.util.release_interface(self.protocol.DEVICE, 0)
        self._reader = self._context.Process(
            target=_usb_reader,
            args=(self.serial, self._bundles, self._stop),
            name="hvpm-usb",
        )
        self._reader.start()
        kind, detail = self._bundles.get(timeout=10)
        if kind != "ready":
            raise OSError(f"USB reader did not initialize: {detail}")
        # A lost START acknowledgement can still mean sampling started.
        self.sampling = True
        self._last_packet = time.monotonic()
        self.mon.StartSampling()

    def _collect(self, timeout=0.1):
        if self._bundles is None:
            return False
        try:
            kind, detail = self._bundles.get(timeout=timeout)
        except queue.Empty:
            return False
        if kind == "data":
            self._last_packet = time.monotonic()
            for packet in detail:
                self._packets.put_nowait(packet)
        elif kind == "error":
            self._read_error = OSError(detail)
        elif kind == "end":
            return True
        return False

    def read(self, seconds=0.04):
        end = time.monotonic() + seconds
        batches = []
        while time.monotonic() < end:
            if self._packets.empty():
                self._collect()
            try:
                data, host_ns = self._packets.get_nowait()
            except queue.Empty:
                if (
                    self.sampling
                    and self._reader
                    and not self._reader.is_alive()
                    and not self._read_error
                ):
                    self._read_error = OSError("USB receiver exited unexpectedly")
                if self.sampling and time.monotonic() - self._last_packet > 3:
                    raise OSError("no USB samples for 3 seconds; output state unknown")
                if self._read_error:
                    raise OSError(f"USB reader failed: {self._read_error}")
                break
            batch = self.decoder.packet(data, host_ns)
            batches.append(batch)
            if batch.fault:
                break
        if not batches:
            return None
        return Batch(
            np.concatenate([*[b.rows for b in batches], self.decoder.flush()]),
            b"".join(b.packets for b in batches),
            sum(b.packet_count for b in batches),
            sum(b.dropped for b in batches),
            sum(b.gaps for b in batches),
            sum(b.uncalibrated for b in batches),
            batches[-1].calibrated,
            batches[-1].output_enabled,
            any(b.fault for b in batches),
        )

    def stop(self):
        if self.sampling:
            self.mon.stopSampling()
            self.sampling = False
        if self._reader:
            self._stop.set()
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if self._collect(0.15):
                    break
                if not self._reader.is_alive() and self._bundles.empty():
                    break
            self._reader.join(timeout=1)
            if self._reader.is_alive():
                raise OSError("USB reader did not stop")
            self._reader = None
            self._bundles.close()
            self._bundles.join_thread()
            self._bundles = None
            if self._read_error:
                raise OSError(str(self._read_error))

    def close(self):
        try:
            self.stop()
        finally:
            try:
                if self.protocol.DEVICE is not None:
                    usb.util.dispose_resources(self.protocol.DEVICE)
            finally:
                if self._device_lock:
                    self._device_lock.close()
                    self._device_lock = None
