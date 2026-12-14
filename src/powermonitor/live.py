"""Display native HVPM batches without storing or changing output."""

import json
import math
import shutil
import signal
import sys
import time
from collections import deque
from contextlib import redirect_stdout
from threading import Event

import numpy as np


def waveform(history: deque[tuple[float, float]], columns: int, rows: int) -> list[str]:
    """Plot the recent refresh samples with a current axis and time labels."""
    width = min(100, max(2, columns - 14))
    height = min(10, max(2, rows - 8))
    points = list(history)[-width:]
    values = [value for _, value in points if math.isfinite(value)]
    if not values:
        return ["Waveform: waiting for valid samples"]
    low, high = min(values), max(values)
    padding = max((high - low) * 0.05, abs(high) * 0.01, 0.001)
    low, high = low - padding, high + padding
    grid = [[" " for _ in range(width)] for _ in range(height)]
    previous = None
    # Newest point stays at the right edge; invalid refreshes leave a gap.
    for column, (_, value) in enumerate(points, width - len(points)):
        if not math.isfinite(value):
            previous = None
            continue
        row = round((high - value) / (high - low) * (height - 1))
        if previous is not None:
            for bridge in range(min(previous, row) + 1, max(previous, row)):
                grid[bridge][column] = "|"
        grid[row][column] = "*"
        previous = row
    lines = ["Current (mA), auto-scaled"]
    for row, cells in enumerate(grid):
        level = high - row / (height - 1) * (high - low)
        lines.append(f"{level:10.3f} |" + "".join(cells))
    lines.append("           +" + "-" * width)
    lines.append(f"Time: {points[0][0]:.1f}s -> {points[-1][0]:.1f}s (latest)")
    return lines


def monitor(instrument, interval, seconds=None, plain=False, machine=False):
    cancel = Event()
    handlers = {}
    screen = False
    history = deque(maxlen=100)
    started = time.monotonic()
    deadline = started + seconds if seconds is not None else math.inf
    refresh = started + interval
    count, total = 0, 0.0
    peak, latest = -math.inf, None
    quality = False
    try:
        for signum in (signal.SIGINT, signal.SIGTERM):
            handlers[signum] = signal.signal(signum, lambda *_: cancel.set())
        print(f"HVPM {instrument.serial} | Ctrl+C to stop | output unchanged", file=sys.stderr)
        with redirect_stdout(sys.stderr):
            instrument.start()
        while not cancel.is_set():
            with redirect_stdout(sys.stderr):
                batch = instrument.read()
            if batch is not None:
                quality |= bool(batch.dropped or batch.gaps or batch.uncalibrated or batch.fault)
                values = batch.rows[:, 2]
                values = values[np.isfinite(values)]
                if len(values):
                    count += len(values)
                    total += float(values.sum())
                    peak = max(peak, float(values.max()))
                    latest = float(values[-1])
                if batch.fault:
                    raise OSError("instrument reports output fault")
            now = time.monotonic()
            if now >= refresh or now >= deadline:
                reading = dict(
                    elapsed_s=now - started,
                    current_a=latest if count else None,
                    mean_current_a=total / count if count else None,
                    peak_current_a=peak if count else None,
                    sample_count=count,
                    quality_warning=quality,
                )
                if machine:
                    print(json.dumps(reading, allow_nan=False), flush=True)
                else:
                    line = (
                        (
                            f"{now - started:7.1f}s  I {latest * 1000:9.3f} mA  "
                            f"avg {total / count * 1000:9.3f}  peak {peak * 1000:9.3f} mA"
                        )
                        if count
                        else "Waiting for valid current samples"
                    )
                    if quality:
                        line += "  [sample quality warning]"
                    if not plain and sys.stdout.isatty():
                        history.append((now - started, latest * 1000 if count else math.nan))
                        if not screen:
                            sys.stdout.write("\033[?1049h")
                            screen = True
                        columns, rows = shutil.get_terminal_size()
                        lines = [line, *waveform(history, columns, rows)]
                        sys.stdout.write("\033[H\033[J" + "\n".join(lines) + "\n")
                        sys.stdout.flush()
                    else:
                        print(line, flush=True)
                count, total, peak = 0, 0.0, -math.inf
                refresh = now + interval
            if now >= deadline:
                break
            if batch is None:
                cancel.wait(min(0.01, max(0, deadline - now)))
    finally:
        try:
            with redirect_stdout(sys.stderr):
                instrument.stop()
        finally:
            for signum, handler in handlers.items():
                signal.signal(signum, handler)
            if screen:
                sys.stdout.write("\033[?1049l")
                sys.stdout.flush()
    return 0
