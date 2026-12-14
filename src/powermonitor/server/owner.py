"""USB/control owner plus independent bounded writer; HTTP never calls USB."""

import queue
import threading
import time
import uuid
from copy import deepcopy

from powermonitor.device.hvpm import Instrument, devices, validate_settings


class Owner:
    def __init__(self, store, serial=None, factory=Instrument):
        self.store, self.serial, self.factory = store, serial, factory
        self.lock = threading.RLock()
        self.commands = queue.Queue(maxsize=16)
        self.writes = queue.Queue(maxsize=128)
        self.quit = threading.Event()
        self.status = {
            "state": "offline",
            "record_id": None,
            "device": None,
            "error": None,
            "received": 0,
            "committed": 0,
            "dropped": 0,
            "gaps": 0,
            "uncalibrated": 0,
            "session": str(uuid.uuid4()),
            "calibrated": False,
            "control_owner": None,
            "data_dir": str(store.directory),
        }
        self.instrument = None
        self.writer_error = None
        self.acquisition_error = None
        self.jobs = {}
        self.started = 0
        self.epoch = 0
        self.rate_start = 0.0
        self.rate_base = 0

    def start(self):
        self.store.recover()
        self.writer = threading.Thread(target=self._write, name="hvpm-disk", daemon=True)
        self.worker = threading.Thread(target=self._run, name="hvpm-owner", daemon=True)
        self.writer.start()
        self.worker.start()

    def state(self):
        with self.lock:
            result = deepcopy(self.status)
            if result["state"] == "measuring":
                result["effective_sps"] = (result["received"] - self.rate_base) / max(
                    0.001, time.monotonic() - self.rate_start
                )
            else:
                result["effective_sps"] = None
            result["jobs"] = deepcopy(list(self.jobs.values())[-8:])
            return result

    def claim(self, client, release=False, takeover=False):
        if not isinstance(client, str) or len(client) != 36:
            raise ValueError("invalid client ID")
        if type(release) is not bool or type(takeover) is not bool:
            raise ValueError("release and takeover must be boolean")
        if release and takeover:
            raise ValueError("release and takeover are mutually exclusive")
        with self.lock:
            if self.status["control_owner"] not in (None, client) and not takeover:
                raise RuntimeError("another browser holds control")
            if release and any(j["status"] in ("queued", "running") for j in self.jobs.values()):
                raise RuntimeError("wait for the current operation before releasing control")
            # Transfer permission only. Accepted jobs and acquisition continue;
            # submit checks ownership and operation exclusion under this lock.
            self.status["control_owner"] = None if release else client
            return {"owner": self.status["control_owner"]}

    def submit(self, body, client):
        if not isinstance(body, dict):
            raise ValueError("request must be an object")
        action = body.get("action")
        if action not in ("start", "pause", "resume", "finish", "configure", "connect"):
            raise ValueError("unknown action")
        if body.get("session") != self.status["session"]:
            raise RuntimeError(
                "server session changed; inspect output before submitting a new operation"
            )
        rid = body.get("request_id")
        if not isinstance(rid, str) or len(rid) != 36:
            raise ValueError("request_id must be a UUID")
        uuid.UUID(rid)
        if action == "configure":
            validate_settings(body.get("settings"))
        with self.lock:
            if not client or client != self.status["control_owner"]:
                raise RuntimeError("claim control first")
            if rid in self.jobs:
                if self.jobs[rid]["request"] != body:
                    raise ValueError("request ID reused with different body")
                return deepcopy(self.jobs[rid])
            if len(self.jobs) >= 1024:
                raise RuntimeError("session job limit reached; restart server safely")
            if any(j["status"] in ("queued", "running") for j in self.jobs.values()):
                raise RuntimeError("another operation is active")
            current = self.status["state"]
            allowed = {
                "configure": ("idle", "paused"),
                "start": ("idle",),
                "pause": ("measuring",),
                "resume": ("paused",),
                "finish": ("paused", "measuring", "error"),
                "connect": ("offline",),
            }
            if current not in allowed[action]:
                raise RuntimeError(f"{action} not allowed while {current}")
            if action == "start" and (
                not isinstance(body.get("name"), str)
                or not body["name"].strip()
                or len(body["name"]) > 128
            ):
                raise ValueError("recording name required")
            job = {
                "id": rid,
                "status": "queued",
                "action": action,
                "request": body,
                "error": None,
            }
            self.jobs[rid] = job
            self.commands.put_nowait((job, body))
            return deepcopy(job)

    def _set(self, **values):
        with self.lock:
            self.status.update(values)

    def _write(self):
        while True:
            item = self.writes.get()
            try:
                if item is None:
                    return
                if isinstance(item, threading.Event):
                    item.set()
                    continue
                rid, batch = item
                n = self.store.append(rid, batch)
                with self.lock:
                    self.status["committed"] += n
            except Exception as exc:
                self.writer_error = str(exc)
            finally:
                self.writes.task_done()

    def _barrier(self):
        done = threading.Event()
        self.writes.put(done, timeout=10)
        if not done.wait(10):
            raise OSError("storage flush timeout; record not finalized")
        if self.writer_error:
            raise OSError(self.writer_error)

    def _batch(self, batch):
        if batch is None:
            return
        with self.lock:
            self.status["received"] += len(batch.rows)
            for key in ("dropped", "gaps", "uncalibrated"):
                self.status[key] += getattr(batch, key)
            self.status["calibrated"] = batch.calibrated
            if self.status["device"]:
                self.status["device"] = dict(
                    self.status["device"], output_enabled=batch.output_enabled
                )
        try:
            self.writes.put_nowait((self.status["record_id"], batch))
        except queue.Full:
            raise OSError("storage queue full; acquisition stopped, recording incomplete") from None
        if batch.fault:
            raise OSError("instrument reports overcurrent or thermal fault; output not restarted")

    def _pause(self):
        self.instrument.stop()
        while not self.instrument._packets.empty():
            self._batch(self.instrument.read())
        self._barrier()
        self._set(state="paused", device=self.instrument.status())

    def _execute(self, body):
        action = body["action"]
        state = self.status["state"]
        rid = self.status["record_id"]
        if action == "connect":
            if self.instrument is not None and state != "offline":
                raise RuntimeError("instrument already connected")
            if self.instrument:
                self.instrument.close()
                self.instrument = None
            serial = self.serial
            if serial is None:
                found = devices()
                if not found:
                    raise OSError("No HVPM found; attach the instrument and retry Connect")
                if len(found) != 1:
                    raise ValueError("Multiple instruments found; restart with --serial from scan")
                serial = found[0]["serial"]
            m = self.factory(serial)
            try:
                device = m.connect()
            except Exception:
                m.close()
                raise
            self.instrument = m
            self._set(device=device, state="idle", error=None)
            return
        if self.instrument is None:
            raise RuntimeError("instrument offline")
        if action == "configure":
            if state not in ("idle", "paused"):
                raise RuntimeError("pause acquisition before changing output")
            config = self.instrument.configure(body["settings"])
            if rid:
                self.store.event(rid, "configure", config)
            self._set(device=config)
        elif action == "start":
            if state != "idle":
                raise RuntimeError("finish the current recording first")
            rid = self.store.create(body.get("name"), self.status["device"])
            self.writer_error = None
            self.acquisition_error = None
            self.epoch = 0
            self.started = time.monotonic()
            self._set(
                record_id=rid,
                received=0,
                committed=0,
                dropped=0,
                gaps=0,
                uncalibrated=0,
                error=None,
                calibrated=False,
            )
            self.rate_start = time.monotonic()
            self.rate_base = 0
            self.instrument.start()
            self._set(state="measuring")
        elif action == "pause":
            if state != "measuring":
                raise RuntimeError("not measuring")
            self._pause()
        elif action == "resume":
            if state != "paused":
                raise RuntimeError("not paused")
            meta = self.store.metadata(rid)
            self.epoch += 1
            # Explicit new epoch: preserve pause gap and never integrate across it.
            self.rate_start = time.monotonic()
            self.rate_base = self.status["received"]
            self.instrument.start(
                max(meta["end"], time.monotonic() - self.started), self.epoch * 1000000
            )
            self._set(state="measuring", calibrated=False)
        elif action == "finish":
            if not rid:
                self.instrument.stop()
                self._set(state="idle", error=None, device=self.instrument.status())
                return
            previous = state
            self._pause()
            self.store.finish(
                rid,
                "interrupted" if previous == "error" or self.acquisition_error else "complete",
            )
            self._set(
                record_id=None,
                state="idle",
                error=None,
                device=self.instrument.status(),
            )

    def _run(self):
        try:
            self._execute({"action": "connect"})
        except Exception as exc:
            self._set(state="offline", error=str(exc))
        while not self.quit.is_set():
            try:
                job, body = self.commands.get(
                    timeout=0 if self.status["state"] == "measuring" else 0.05
                )
            except queue.Empty:
                job = None
            if job:
                with self.lock:
                    job["status"] = "running"
                try:
                    self._execute(body)
                    with self.lock:
                        job["status"] = "succeeded"
                except Exception as exc:
                    with self.lock:
                        job.update(status="failed", error=str(exc))
                    if body["action"] == "connect" and self.instrument is None:
                        self._set(state="offline", device=None, error=str(exc))
                    # A failed mutating USB operation has uncertain effects.
                    if body["action"] in (
                        "configure",
                        "start",
                        "resume",
                        "pause",
                        "finish",
                    ):
                        self._set(
                            state="error",
                            error=str(exc),
                            device=dict(self.status["device"], output_enabled=None)
                            if self.status["device"]
                            else None,
                        )
                        if body["action"] in ("start", "resume", "pause", "finish"):
                            try:
                                self.instrument.stop()
                            except Exception:
                                pass  # Keep unknown/error state; never reset output.
            if self.status["state"] == "measuring":
                try:
                    self._batch(self.instrument.read())
                    if self.writer_error:
                        raise OSError(self.writer_error)
                except Exception as exc:
                    self.acquisition_error = str(exc)
                    self._set(
                        state="error",
                        error=str(exc),
                        device=dict(self.status["device"], output_enabled=None)
                        if self.status["device"]
                        else None,
                    )
                    try:
                        self.instrument.stop()
                    except Exception:
                        pass
        try:
            if self.instrument:
                self.instrument.stop()
            if self.status["record_id"]:
                while not self.instrument._packets.empty():
                    self._batch(self.instrument.read())
                self._barrier()
                self.store.finish(self.status["record_id"], "interrupted")
        except Exception as exc:
            self._set(error=str(exc))
        finally:
            if self.instrument:
                self.instrument.close()

    def close(self):
        self.quit.set()
        self.worker.join(timeout=15)
        if self.worker.is_alive():
            raise RuntimeError("device worker did not stop")
        self.writes.put(None, timeout=10)
        self.writer.join(timeout=15)
