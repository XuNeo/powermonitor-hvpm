"""One SQLite file per run; raw packets and calibrated samples commit together.

Queries use fixed-size chunk summaries for full windows and original samples
at their edges. Browser work is bounded by time and returned envelope vertices.
"""

import csv
import io
import json
import math
import re
import sqlite3
import time
import uuid
from contextlib import closing
from pathlib import Path

import numpy as np

from powermonitor.device.hvpm import COLUMNS, RATE

FIELDS = ("main_a", "usb_a", "main_v", "usb_v", "main_w", "usb_w")
INDICES = [COLUMNS.index(f) for f in FIELDS]
UNITS = dict(zip(FIELDS, ("A", "A", "V", "V", "W", "W")))
STEP = 1 / RATE


def summary(rows):
    if not len(rows):
        return None
    values = rows[:, INDICES]
    return {
        "segments": 1 + int(np.count_nonzero(np.diff(rows[:, 1]))),
        "count": len(rows),
        "sum": values.sum(axis=0).tolist(),
        "mean": values.mean(axis=0).tolist(),
        "m2": ((values - values.mean(axis=0)) ** 2).sum(axis=0).tolist(),
        "min": values.min(axis=0).tolist(),
        "max": values.max(axis=0).tolist(),
        "extrema": {
            f: [
                np.nan_to_num(rows[np.argmin(rows[:, i])]).tolist(),
                np.nan_to_num(rows[np.argmax(rows[:, i])]).tolist(),
            ]
            for f, i in zip(FIELDS, INDICES)
        },
        "first": np.nan_to_num(rows[0]).tolist(),
        "last": np.nan_to_num(rows[-1]).tolist(),
    }


def merge(a, b):
    if a is None:
        return b
    if b is None:
        return a
    n, m = a["count"], b["count"]
    mean1, mean2 = np.array(a["mean"]), np.array(b["mean"])
    delta = mean2 - mean1
    return {
        "segments": a["segments"] + b["segments"] - int(a["last"][1] == b["first"][1]),
        "count": n + m,
        "sum": (np.array(a["sum"]) + b["sum"]).tolist(),
        "mean": (mean1 + delta * m / (n + m)).tolist(),
        "m2": (np.array(a["m2"]) + b["m2"] + delta * delta * n * m / (n + m)).tolist(),
        "min": np.minimum(a["min"], b["min"]).tolist(),
        "max": np.maximum(a["max"], b["max"]).tolist(),
        "first": a["first"],
        "last": b["last"],
    }


class Store:
    def __init__(self, directory):
        self.directory = Path(directory).expanduser().resolve()
        self.directory.mkdir(parents=True, exist_ok=True)

    def path(self, rid):
        if not isinstance(rid, str) or not re.fullmatch("[0-9a-f]{32}", rid):
            raise ValueError("invalid recording ID")
        p = self.directory / f"{rid}.sqlite"
        if p.is_symlink() or not p.is_file():
            raise FileNotFoundError(rid)
        return p

    def db(self, rid):
        db = sqlite3.connect(f"file:{self.path(rid)}?mode=rw", uri=True, timeout=2)
        db.row_factory = sqlite3.Row
        return db

    def recover(self):
        for record in self.list():
            if record["status"] == "recording":
                self.finish(record["id"], "interrupted")

    def create(self, name, config):
        if not isinstance(name, str) or not name.strip() or len(name) > 128:
            raise ValueError("recording name required (up to 128 characters)")
        rid = uuid.uuid4().hex
        with closing(sqlite3.connect(self.directory / f"{rid}.sqlite")) as db, db:
            db.executescript("""PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;
            PRAGMA user_version=1;
            CREATE TABLE info (id TEXT, name TEXT, created_ns INTEGER, status TEXT, config TEXT,
              records INTEGER DEFAULT 0, packets INTEGER DEFAULT 0, dropped INTEGER DEFAULT 0,
              gaps INTEGER DEFAULT 0, uncalibrated INTEGER DEFAULT 0, end REAL DEFAULT 0,
              revision INTEGER DEFAULT 0, totals TEXT);
            CREATE TABLE chunks (id INTEGER PRIMARY KEY, start REAL,
              end REAL, stats TEXT, data BLOB);
            CREATE INDEX time_idx ON chunks(start);
            CREATE INDEX end_idx ON chunks(end);
            CREATE TABLE packets (id INTEGER PRIMARY KEY, data BLOB);
            CREATE TABLE events (id INTEGER PRIMARY KEY, at_ns INTEGER, kind TEXT, detail TEXT);
            """)
            db.execute(
                "INSERT INTO info(id,name,created_ns,status,config) VALUES(?,?,?,?,?)",
                (rid, name, time.time_ns(), "recording", json.dumps(config)),
            )
        return rid

    def event(self, rid, kind, detail):
        with closing(self.db(rid)) as db, db:
            db.execute(
                "INSERT INTO events(at_ns,kind,detail) VALUES(?,?,?)",
                (time.time_ns(), kind, json.dumps(detail)),
            )

    def append(self, rid, batch):
        rows = np.asarray(batch.rows, dtype="<f8")
        if (
            rows.ndim != 2
            or rows.shape[1] != len(COLUMNS)
            or not np.isfinite(rows[:, [0, 1] + INDICES]).all()
        ):
            raise ValueError("invalid sample batch")
        if len(rows) > 1 and np.any(np.diff(rows[:, 0]) <= 0):
            raise ValueError("non-monotonic time")
        with closing(self.db(rid)) as db, db:
            meta = db.execute("SELECT * FROM info").fetchone()
            if meta["status"] != "recording":
                raise RuntimeError("recording is finalized")
            if len(rows) and rows[0, 0] < meta["end"] - 1e-10:
                raise ValueError("sample time overlaps previous batch")
            if batch.packets:
                db.execute("INSERT INTO packets(data) VALUES(?)", (batch.packets,))
            totals = merge(json.loads(meta["totals"]) if meta["totals"] else None, summary(rows))
            boundaries = np.r_[0, np.flatnonzero(np.diff(rows[:, 1])) + 1, len(rows)]
            for lo, hi in zip(boundaries[:-1], boundaries[1:]):
                for offset in range(lo, hi, 512):
                    chunk = rows[offset : min(hi, offset + 512)]
                    db.execute(
                        "INSERT INTO chunks(start,end,stats,data) VALUES(?,?,?,?)",
                        (
                            float(chunk[0, 0]),
                            float(chunk[-1, 0]) + STEP,
                            json.dumps(summary(chunk), allow_nan=False),
                            chunk.tobytes(),
                        ),
                    )
            end = float(rows[-1, 0]) + STEP if len(rows) else meta["end"]
            db.execute(
                "UPDATE info SET records=records+?, packets=packets+?, "
                "dropped=dropped+?, gaps=gaps+?, "
                "uncalibrated=uncalibrated+?, end=?, totals=?, revision=revision+1",
                (
                    len(rows),
                    batch.packet_count,
                    batch.dropped,
                    batch.gaps,
                    batch.uncalibrated,
                    end,
                    json.dumps(totals, allow_nan=False),
                ),
            )
        return len(rows)

    def metadata(self, rid):
        with closing(self.db(rid)) as db:
            result = dict(db.execute("SELECT * FROM info").fetchone())
            result["config"] = json.loads(result["config"])
            result.pop("totals", None)
            return result

    def list(self):
        result = []
        for path in self.directory.glob("*.sqlite"):
            if not re.fullmatch("[0-9a-f]{32}", path.stem) or path.is_symlink():
                continue
            try:
                result.append(self.metadata(path.stem))
            except (sqlite3.Error, ValueError):
                continue
        return sorted(result, key=lambda r: r["created_ns"], reverse=True)

    def finish(self, rid, status="complete"):
        with closing(self.db(rid)) as db, db:
            db.execute("UPDATE info SET status=?, revision=revision+1", (status,))

    @staticmethod
    def validate_range(start, end):
        if isinstance(start, bool) or isinstance(end, bool):
            raise ValueError("numeric time range required")
        try:
            start, end = float(start), float(end)
        except (TypeError, ValueError, OverflowError):
            raise ValueError("invalid time range") from None
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
            raise ValueError("range must be finite, nonnegative and increasing")
        return start, end

    def query(self, rid, start, end, pixels=1000, fields=FIELDS, rolling=False):
        start, end = self.validate_range(start, end)
        if type(pixels) is not int or not 16 <= pixels <= 2400:
            raise ValueError("pixels must be 16..2400")
        if (
            not isinstance(fields, (list, tuple))
            or len(fields) > len(FIELDS)
            or any(f not in FIELDS for f in fields)
        ):
            raise ValueError("invalid fields")
        deadline = time.monotonic() + 3
        with closing(self.db(rid)) as db:
            db.execute("BEGIN")
            meta = dict(db.execute("SELECT * FROM info").fetchone())
            window = end - start
            if rolling:
                end = max(STEP, meta["end"])
                start = max(0, end - window)
            width = (end - start) / pixels

            def envelope(field, b, low, high):
                col = COLUMNS.index(field)
                prev = bins[field].get(int(b))
                if prev:
                    low = low if low[col] < prev[0][col] else prev[0]
                    high = high if high[col] > prev[1][col] else prev[1]
                bins[field][int(b)] = (low, high)

            bins = {f: {} for f in fields}
            total = None
            for chunk in db.execute(
                "SELECT id,start,end,stats FROM chunks INDEXED BY end_idx "
                "WHERE start < ? AND end > ? ORDER BY start",
                (end, start),
            ):
                if time.monotonic() > deadline:
                    raise RuntimeError("query too large; narrow the time window")
                whole = start <= chunk["start"] and chunk["end"] <= end
                stat = json.loads(chunk["stats"]) if whole else None
                if whole and not fields:
                    total = merge(total, stat)
                    continue
                if whole and int((chunk["start"] - start) / width) == int(
                    (stat["last"][0] - start) / width
                ):
                    total = merge(total, stat)
                    b = min(pixels - 1, int((chunk["start"] - start) / width))
                    for field in fields:
                        envelope(field, b, *stat["extrema"][field])
                    continue
                raw = np.frombuffer(
                    db.execute("SELECT data FROM chunks WHERE id=?", (chunk["id"],)).fetchone()[0],
                    dtype="<f8",
                ).reshape((-1, len(COLUMNS)))
                raw = raw[(raw[:, 0] >= start) & (raw[:, 0] < end)]
                if not len(raw):
                    continue
                stat = stat or summary(raw)
                total = merge(total, stat)
                # min/max preserve transient peaks, never average for plotting.
                idx = np.minimum(pixels - 1, ((raw[:, 0] - start) / width).astype(int))
                for field in fields:
                    col = COLUMNS.index(field)
                    for lo, hi in zip(
                        np.r_[0, np.flatnonzero(np.diff(idx)) + 1],
                        np.r_[np.flatnonzero(np.diff(idx)) + 1, len(raw)],
                    ):
                        b = idx[lo]
                        subset = raw[lo:hi]
                        low = subset[np.argmin(subset[:, col])]
                        high = subset[np.argmax(subset[:, col])]
                        envelope(field, b, low, high)
            series = {}
            for field in fields:
                col = COLUMNS.index(field)
                points = []
                prev = None
                for b in sorted(bins[field]):
                    for row in sorted(bins[field][b], key=lambda r: r[0]):
                        if prev is not None and prev[0] == row[0]:
                            continue
                        if prev is not None and prev[1] != row[1]:
                            points.append([(prev[0] + row[0]) / 2, None])
                        points.append([float(row[0]), float(row[col])])
                        prev = row
                series[field] = {"unit": UNITS[field], "points": points}
            stats = self._stats(total, start, end, window, total["segments"] if total else 0, meta)
            return {
                "start": start,
                "end": end,
                "revision": meta["revision"],
                "series": series,
                "stats": stats,
                "totals": self._stats(
                    json.loads(meta["totals"]) if meta.get("totals") else None,
                    0,
                    meta["end"],
                    meta["end"],
                    0,
                    meta,
                ),
                "record_status": meta["status"],
                "latest": dict(zip(FIELDS, [total["last"][i] for i in INDICES])) if total else {},
            }

    @staticmethod
    def _stats(s, start, end, window, segments, meta):
        segments = s["segments"] if s else 0
        count = s["count"] if s else 0
        clipped = max(0, s["last"][0] + STEP - end) if s else 0
        coverage = count * STEP - clipped
        metrics = {}
        if s:
            for j, field in enumerate(FIELDS):
                metrics[field] = {
                    "unit": UNITS[field],
                    "min": s["min"][j],
                    "max": s["max"][j],
                    "mean": s["mean"][j],
                    "std": math.sqrt(max(0, s["m2"][j] / count)),
                }
        return {
            "start": start,
            "end": end,
            "window_s": window,
            "span_s": end - start,
            "covered_s": coverage,
            "count": count,
            "segments": segments,
            "warming": end < window,
            "complete": count > 0
            and abs(coverage - (end - start)) < STEP * 1.5
            and segments == 1
            and meta["gaps"] == 0,
            "time_basis": "nominal 200 us observation slots; not hardware timestamps",
            "timing_uncertain": meta["gaps"] > 0,
            "record_dropped": meta["dropped"],
            "record_gaps": meta["gaps"],
            "metrics": metrics,
            "charge_mah": (s["sum"][0] * STEP - clipped * s["last"][2]) / 3.6 if s else None,
            "energy_mwh": (s["sum"][4] * STEP - clipped * s["last"][7]) / 3.6 if s else None,
        }

    def csv(self, rid):
        with closing(self.db(rid)) as db:
            output = io.StringIO()
            writer = csv.writer(output)
            writer.writerow(COLUMNS)
            yield output.getvalue()
            output.seek(0)
            output.truncate(0)
            for row in db.execute("SELECT data FROM chunks ORDER BY start"):
                writer.writerows(
                    ["" if not np.isfinite(v) else v for v in values]
                    for values in np.frombuffer(row[0], dtype="<f8").reshape((-1, len(COLUMNS)))
                )
                yield output.getvalue()
                output.seek(0)
                output.truncate(0)
