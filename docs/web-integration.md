# Web UI integration

The former Qt UI and its acquisition/backend pipeline are removed. The accepted
HVPM browser implementation is now under `src/powermonitor/{device,recording,server}`
and `frontends/`. One private PyMonsoon SDK remains at the existing pinned revision.
CLI and web call the same instrument adapter, with a maximum output setting of 4.2 V.

Only scan/status/output on|off/live/serve remain. No old capture/analysis commands,
GUI switches, simulator or external hardware lock service are required. User files,
including .pmcap directories and existing SQLite recordings, are not deleted.
The current browser uses the unchanged SQLite format; .pmcap import is not included.

Tests cover CLI dispatch/errors/cleanup, invalid voltages before I/O, 4.2 V acceptance,
no prior-off gate, JSON and terminal rendering, storage, web API, control takeover,
rolling/ROI independence, narrow windows and bundled browser assets. Mock output tests
are not physical output measurements. No connected-load setpoint is changed during integration.

Earlier documents in this directory describe the retired desktop version; their Qt,
CLI, voltage-range and performance claims do not apply to this version. Existing HVPM
web hardware results are recorded in the source project's VALIDATION.md; this port
must not be described as a new hardware no-loss or cross-platform validation.

## Executed checks (2026-12-14)

- Python 3.10 and 3.13: hardware-free suite with warnings as errors; private SDK
  unchanged. Python 3.10 needs the pre-1.46 telemetry API used by its supported
  FastAPI series, pinned only for that interpreter range.
- Browser: 12 cases, including 4.2 V form boundary, folding, narrow-window resize,
  rolling/ROI independence and control takeover; frontend units: 2 cases.
- Wheel and source distribution build, strict metadata validation, clean Python
  environment installation and actual offline HTTP startup without Node/Qt.
- A temporary recording created by the original Web Store produced identical
  metadata, waveform and ROI results through the migrated Store.
- Existing services and user recordings remain untouched. No output change or
  hardware sampling command was issued. Mac hardware and remote CI were not run.
