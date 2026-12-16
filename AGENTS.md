# AGENTS.md

`pdf-auto` is the NSLS-II PDF beamline area-detector reduction workflow. It
consumes Bluesky run documents over **ZMQ**, loads runs from Tiled, integrates
images with pyFAI, runs PDFgetX reduction, and re-publishes a `reduced` analysis
stream that separate SaveData and PlotData processes consume. `README.md` is
thorough — read it for domain, config, and output details. This file only covers
agent-specific gotchas.

> **This branch has no Kafka.** The old Kafka file-writing consumer
> (`consumer.py`) was removed; that version lives on another branch. Do not
> re-add `bluesky-kafka`/`nslsii` or a `consumer.py` here.
>
> **Keep `databroker` in the deps.** It has no direct import, but it registers
> Tiled's BlueskyRun structure clients so `from_profile('pdf')[uid]` returns a
> `BlueskyRun` with `.start`/`.stop`/`.<stream>` — which `ImageData2D` relies on
> (`self.run.start[...]`). Without it Tiled returns bare `Container`s and the
> reducer raises `AttributeError: 'Container' object has no attribute 'start'`.
> (`nslsii` used to pull it in transitively; dropping `nslsii` dropped it.)

## Environment reality vs. deployment target

- The project targets **`linux-64` only** (`pixi.toml`). Even on a linux
  checkout, `pixi install` / `pixi run pdf-analysis` will not fully work off the
  beamline workstation: they pull the beamline-local PDFgetX wheel at
  `/home/xf28id1/...` and expect beamline paths/services. Do not "fix" those
  absolute paths; they are the beamline deployment and are intentional (see
  README).
- For local dev, use plain Python 3.12 + `pip install -e '.[dev]'`, not Pixi.

## Commands (local dev)

```bash
pytest                 # offline suite only; runs without beamline services
ruff check .           # legacy/ is excluded via pyproject
ruff format --check .
mypy                   # files = src, tests (config in pyproject)
```

- `pytest` runs under `filterwarnings = error` and `--strict-markers`: any
  unexpected warning or unregistered marker fails the run.
- Tests requiring beamline services must use the registered `beamline` marker.
  The default suite is offline. CI (`.github/workflows/test.yml`) runs `pytest`
  on ubuntu with `MPLBACKEND=Agg`, installing only the base package + pytest —
  so the offline suite must never import beamline-extra deps at collection time.

## Package layout (subpackages)

`src/pdf_auto/` is grouped by responsibility:

- `reduction/` — `image_processing.py`, `integration.py`, `reduction.py` (the
  compute pipeline; `PDFReducer` = `pdf_auto.reduction.reduction.PDFReducer`).
- `callbacks/` — `live_dispatcher.py`, `save_data.py`, `plot_callback.py`,
  `analysis_stream.py` (Bluesky stream callbacks + the pure payload helpers).
- `plotting/` — `plotting.py`, `plot_widgets.py` (Matplotlib figures + tuners).
- `core/` — `utilities.py`, `routing.py`, `qt_kicker.py` (shared helpers).
- top level — `cli.py`, `config.py`, `__main__.py`, `__init__.py`.

Intra-package imports are relative and cross subpackages, e.g.
`from ..core.utilities import ...`, `from ..reduction import reduction`. Ruff
line length 88, target py312. `legacy/` is excluded from tooling (dead reference
code); do not treat it as an entrypoint.

## Import boundary (critical for local work)

Beamline-only deps (`bluesky`, `event_model`, `tiled`, `diffpy.pdfgetx`,
`pyFAI`) are in the `beamline` extra and are NOT installed by default. (This
branch no longer depends on `pdfstream`: `get_pdf` was reimplemented directly on
`diffpy.pdfgetx` in `reduction/reduction.py`, and the Qt kicker is vendored in
`core/qt_kicker.py`.) These modules import the beamline deps at top level and
will fail to import off-beamline:

- `reduction/image_processing.py`, `reduction/integration.py`,
  `reduction/reduction.py`, `plotting/plot_widgets.py`, `plotting/plotting.py`
  (via `plot_widgets`), `callbacks/live_dispatcher.py`, `callbacks/save_data.py`,
  `callbacks/plot_callback.py`

Off-beamline-safe modules (imported by the offline tests): `cli.py`,
`config.py`, `core/routing.py`, `core/utilities.py`, `core/qt_kicker.py`
(Matplotlib/Qt imported lazily inside the function), `core/file_formats.py`,
`callbacks/analysis_stream.py`. Keep new importable-anywhere logic in these; keep
beamline imports isolated to the modules above so the offline suite stays green.

- `cli.py` must stay import-safe: `main`/`save_main`/`plot_main` import their
  beamline runners **lazily inside the function** (from `.callbacks.*`), never
  at module top. Tests import `cli` and its parsers directly.

## Entrypoints (three ZMQ processes)

All are `python -m pdf_auto ...` → `cli`; `__main__.py` routes first arg
`save`→`save_main`, `plot`→`plot_main`, else `main` (analysis):

- `pixi run pdf-analysis` = `python -m pdf_auto pdf` → `cli:main` →
  `callbacks.live_dispatcher.run_analysis_stream_zmq`: ZMQ-driven, compute-only
  `PDFAnalysisDispatcher` that publishes the `reduced` stream. The CLI arg
  (`pdf`) is the Tiled profile name.
- `pixi run pdf-save` = `python -m pdf_auto save` → `cli:save_main` →
  `callbacks.save_data.run_save_data_zmq`: subscribes and writes
  tiff/iq/tth/sq/fq/gr.
- `pixi run pdf-tiled` = `python -m pdf_auto tiled` → `cli:tiled_main` →
  `callbacks.tiled_writer.run_tiled_writer_zmq`: subscribes and writes each
  selected-detector (`[TILED WRITE] detectors`, default Pilatus) reduction to
  Tiled in pdfstream's analysis-run layout. The key mapping is pure, in
  `callbacks.tiled_payload`; the writer buffers each run's start and writes
  nothing for runs with no selected reduction (darks, Perkin Elmer).
- `pixi run pdf-plot` = `python -m pdf_auto plot` → `cli:plot_main` →
  `callbacks.plot_callback.run_plot_zmq`: subscribes and draws figures.
  `PlotData` subclasses `QtAwareCallback` (teleports docs to the main GUI
  thread) and reuses `plotting.ImagePlotter`, plotting from the inline reduced
  arrays (no file re-read). `run_plot_zmq` installs `core.qt_kicker` so the Qt
  event loop stays live while `RemoteDispatcher` blocks the thread.

Config resolution lives in `config.resolve_config_path()` (import-safe, no
beamline deps). Precedence: `--config` > `$PDF_AUTO_CONFIG` > the beamline
absolute `DEFAULT_CONFIG_PATH` *if it exists* > the packaged template
`pdf_auto/data/pdf_auto_config.ini`. `--config` defaults to `None` in argparse;
each `*_main` resolves at runtime (do not restore a concrete argparse default —
tests assert `args.config is None`). The packaged template keeps structural
defaults + ZMQ socket names but placeholders the `[PATH]` site roots; the live
beamline INI stays at the repo root and is picked up by the absolute-path
fallback. The template ships as package data (`[tool.hatch.build] artifacts`),
so keep `pdf_auto/data/` (with its `__init__.py`) in the wheel.

## ZMQ analysis stream (pdf-analysis → pdf-save)

The reduction was split into a Bluesky secondary stream: `PDFAnalysisDispatcher`
runs the pipeline (compute-only, no file I/O) and **publishes** a `reduced`
event; `SaveData` **subscribes** and writes tiff/iq/tth/sq/fq/gr. Hard-won
gotchas (all cost real beamline debugging):

- **`PDFAnalysisDispatcher.emit()` is overridden to skip schema validation.**
  The base `LiveDispatcher.emit` calls `schema_validators[name].validate(doc)`
  before dispatching; our `reduced` event `data` holds numpy arrays and dicts
  (`image`, `cake`, `pdf_arrays`, `integration_md`) that fail the strict
  event-model schema, so validation would silently block emission. Do not
  re-add validation to that path.
- **Never put the live diffpy `PDFGetter` object in the published event.** It
  does not reliably survive `pickle`, and `RemoteDispatcher` silently drops
  undeserializable messages. The reducer returns picklable output arrays
  (`reduction.reduction.PDFReducer.pdfgetter_arrays` → `{out_type: (2, N)
  array}`); `callbacks.save_data.write_pdf_arrays` writes them in the same
  layout as pdfstream's `write_pdfgetter`. `run_save_data_zmq` uses
  `strict=True` so future deserialization failures raise loudly instead of
  vanishing.
- **`[PUBLISH TO]` is one proxy's in/out sockets** (the `pdf-ipc-in-ipc-out`
  proxy): `publish_host = .../pdf-ipc-in-ipc-out/in.sock` (pdf-analysis's
  Publisher pushes documents IN here) and `subscribe_host =
  .../pdf-ipc-in-ipc-out/out.sock` (pdf-save/pdf-plot RemoteDispatcher reads
  OUT here). Publishing to the `out.sock` (or a different proxy) silently drops
  everything — pdf-analysis still prints its `[EMIT]` lines but nothing reaches
  the subscribers. `read_publish_config` returns `(publish_host,
  subscribe_host, prefix)`; a legacy single `host` key still falls back for
  both. Each `run_*` now prints `using INI: <path>` and the resolved
  publish/subscribe host at startup — compare the two terminals if the stream
  goes dark.
- Reduction methods are **compute-only** (`compute_processed_image`,
  `pct_integration`, `compute_pdfgetter`/`get_gr` return data, not files);
  `callbacks.save_data.SaveData` is the sole writer.
- ZMQ callbacks run in an asyncio loop with no TTY — use `print(..., flush=True)`
  or output won't appear.

## Deployment: pixi installs pdf-auto from git

`pixi.toml` lists `pdf-auto` in `[pypi-dependencies]` as a **git-branch**
dependency (`{ git = ".../pdf-auto.git", branch = "Live_dispatcher" }`), so
`pixi install` pulls what is **pushed** to that branch — not the local working
tree. Push commits before `pixi install` to update the deployed package. Because
the package is installed, the `[tasks]` no longer set `PYTHONPATH` (only
`MPLBACKEND=qtagg`). If you rename the branch or fork, update this dependency and
`test_deployment_config.py`.

## Do not touch without cause

- Beamline-absolute paths in `pixi.toml`, `config.py`, and `pdf_auto_config.ini`
  (including the `[LISTEN TO]` / `[PUBLISH TO]` ZMQ sockets) are deployment
  values, not placeholders. `test_deployment_config.py` asserts the Pixi task
  set (`pdf-analysis`, `pdf-save`, `pdf-plot`, `pdf-tiled`), the `pdf-auto` git dependency,
  the conda dependency set, and the INI `[LISTEN TO]`/`[PUBLISH TO]` sections —
  update it if you change those.
