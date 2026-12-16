"""``pdf-tiled`` against a real local Tiled server.

Needs the beamline extras (bluesky, event-model, tiled with its server and
bluesky-tiled-plugins); skipped where they are not installed, as in CI.
"""

import uuid

import numpy as np
import pytest

pytest.importorskip("bluesky")
pytest.importorskip("zmq")
pytest.importorskip("event_model")
pytest.importorskip("bluesky_tiled_plugins")
tiled_server = pytest.importorskip("tiled.server")

from bluesky_tiled_plugins import TiledWriter  # noqa: E402
from tiled.client import from_uri  # noqa: E402

from pdf_auto.callbacks.analysis_stream import (  # noqa: E402
    ANALYSIS_STREAM_NAME,
    analysis_data_keys,
)
from pdf_auto.callbacks.tiled_writer import PDFStreamTiledWriter  # noqa: E402


def _analysis_run(detector: str, *, reduced: bool = True) -> list[tuple[str, dict]]:
    """Documents as PDFAnalysisDispatcher publishes them for one raw run."""
    start = {
        "uid": str(uuid.uuid4()),
        "time": 1.7e9,
        "original_run_uid": "raw-" + detector,
        "detectors": [detector],
        "sample_name": "Ni",
        "scan_id": 7,
    }
    docs: list[tuple[str, dict]] = [("start", start)]
    if reduced:
        q = np.linspace(0.5, 25.0, 40)
        r = np.linspace(0.0, 10.0, 30)
        data = {
            "raw_uid": start["original_run_uid"],
            "acq_mode": "PDF",
            "sample_name": "Ni",
            "detector": detector,
            "iq_file": "/data/x.iq",
            "q": q,
            "iq": np.exp(-((q - 3.0) ** 2)),
            "tth": np.linspace(1.0, 30.0, 40),
            "image": np.ones((8, 8), dtype=np.float32),
            "cake": np.ones((4, 40)),
            "integration_md": {"poni": "x"},
            "pdf_arrays": {
                "sq": np.vstack([q, q]),
                "fq": np.vstack([q, q]),
                "gr": np.vstack([r, np.sin(r)]),
            },
            "stitched": True,
        }
        descriptor = {
            "uid": str(uuid.uuid4()),
            "run_start": start["uid"],
            "name": ANALYSIS_STREAM_NAME,
            "data_keys": analysis_data_keys(data),
            "time": 1.7e9,
        }
        event = {
            "uid": str(uuid.uuid4()),
            "descriptor": descriptor["uid"],
            "seq_num": 1,
            "time": 1.7e9 + 5,
            "data": data,
            "timestamps": {k: 1.7e9 + 5 for k in data},
        }
        docs += [("descriptor", descriptor), ("event", event)]
    docs.append(
        (
            "stop",
            {
                "uid": str(uuid.uuid4()),
                "run_start": start["uid"],
                "time": 1.7e9 + 6,
                "exit_status": "success",
            },
        )
    )
    return docs


@pytest.fixture
def catalog():
    with tiled_server.SimpleTiledServer() as server:
        client = from_uri(server.uri)
        yield client
        client.context.close()


def _feed(callback, docs) -> str:
    for name, doc in docs:
        callback(name, doc)
    return docs[0][1]["uid"]


def test_pilatus_run_reads_back_in_pdfstream_layout(catalog) -> None:
    callback = PDFStreamTiledWriter(TiledWriter(catalog), ("pilatus",))
    docs = _analysis_run("pilatus1")
    uid = _feed(callback, docs)
    reduced = docs[2][1]["data"]

    run = catalog[uid]
    assert run.metadata["start"]["original_run_uid"] == "raw-pilatus1"
    assert run.metadata["start"]["reduced_by"] == "pdf-auto"
    assert run.metadata["stop"]["exit_status"] == "success"
    assert list(run) == ["primary"]

    # Read key by key: the arrays differ in length and TiledWriter stores each
    # as ("time", "dim_1"), so the whole stream does not merge into one Dataset.
    primary = run["primary"]
    assert "image" not in primary
    assert "cake" not in primary
    np.testing.assert_allclose(primary["chi_Q"].read()[0], reduced["q"])
    np.testing.assert_allclose(primary["chi_I"].read()[0], reduced["iq"])
    np.testing.assert_allclose(
        primary["gr_G"].read()[0], reduced["pdf_arrays"]["gr"][1]
    )


def test_other_detectors_and_unreduced_runs_are_not_written(catalog) -> None:
    callback = PDFStreamTiledWriter(TiledWriter(catalog), ("pilatus",))
    pe_uid = _feed(callback, _analysis_run("pe1c"))
    dark_uid = _feed(callback, _analysis_run("pilatus1", reduced=False))

    assert pe_uid not in catalog
    assert dark_uid not in catalog


def test_a_failed_write_does_not_stop_the_next_run(catalog) -> None:
    calls = {"n": 0}
    writer = TiledWriter(catalog)

    def flaky(name, doc):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Tiled unreachable")
        return writer(name, doc)

    callback = PDFStreamTiledWriter(flaky, ("pilatus",))
    first = _feed(callback, _analysis_run("pilatus1"))
    second = _feed(callback, _analysis_run("pilatus1"))

    assert first not in catalog
    assert second in catalog
