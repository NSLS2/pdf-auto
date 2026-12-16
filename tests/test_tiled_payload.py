"""Offline tests for the pdfstream-layout mapping used by ``pdf-tiled``."""

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from pdf_auto.callbacks.tiled_payload import (
    PDFSTREAM_ARRAY_KEYS,
    PDFSTREAM_SCALAR_KEYS,
    TiledWriteConfig,
    detector_selected,
    pdfstream_data_keys,
    pdfstream_event_data,
    pdfstream_start_metadata,
    read_tiled_write_config,
)

REPOSITORY_ROOT = Path(__file__).parents[1]


def _reduced(with_pdf: bool) -> dict:
    q = np.linspace(0.5, 25.0, 50)
    iq = np.exp(-((q - 3.0) ** 2))
    data: dict[str, Any] = {
        "raw_uid": "raw-1",
        "acq_mode": "PDF" if with_pdf else "XRD",
        "sample_name": "Ni",
        "detector": "pilatus1",
        "q": q,
        "iq": iq,
        "tth": np.linspace(1.0, 30.0, 50),
        "image": np.ones((4, 4)),
        "integration_md": {"poni": "x"},
        "stitched": True,
    }
    if with_pdf:
        r = np.linspace(0.0, 10.0, 20)
        data["pdf_arrays"] = {
            "sq": np.vstack([q, iq + 1.0]),
            "fq": np.vstack([q, iq * q]),
            "gr": np.vstack([r, np.sin(r)]),
        }
    return data


def test_event_has_exactly_pdfstreams_keys() -> None:
    data = pdfstream_event_data(_reduced(with_pdf=True))

    assert set(data) == set(PDFSTREAM_ARRAY_KEYS) | set(PDFSTREAM_SCALAR_KEYS)


def test_pdf_run_maps_integration_and_transform() -> None:
    reduced = _reduced(with_pdf=True)
    data = pdfstream_event_data(reduced)

    np.testing.assert_array_equal(data["chi_Q"], reduced["q"])
    np.testing.assert_array_equal(data["chi_I"], reduced["iq"])
    np.testing.assert_array_equal(data["chi_2theta"], reduced["tth"])
    np.testing.assert_array_equal(data["iq_Q"], reduced["q"])
    np.testing.assert_array_equal(data["iq_I"], reduced["iq"])
    np.testing.assert_array_equal(data["sq_S"], reduced["pdf_arrays"]["sq"][1])
    np.testing.assert_array_equal(data["fq_F"], reduced["pdf_arrays"]["fq"][1])
    np.testing.assert_array_equal(data["gr_r"], reduced["pdf_arrays"]["gr"][0])


def test_peak_values_follow_pdfstreams_naming() -> None:
    reduced = _reduced(with_pdf=True)
    data = pdfstream_event_data(reduced)
    peak = int(np.argmax(reduced["iq"]))
    gr = reduced["pdf_arrays"]["gr"]
    gr_peak = int(np.argmax(gr[1]))

    # pdfstream: chi_max is the Q at the peak, chi_argmax the intensity there;
    # gr_max is the peak G(r) and gr_argmax its r.
    assert data["chi_max"] == pytest.approx(reduced["q"][peak])
    assert data["chi_argmax"] == pytest.approx(reduced["iq"][peak])
    assert data["gr_max"] == pytest.approx(gr[1][gr_peak])
    assert data["gr_argmax"] == pytest.approx(gr[0][gr_peak])


def test_xrd_run_fills_pdf_keys_with_placeholders() -> None:
    data = pdfstream_event_data(_reduced(with_pdf=False))

    for key in ("iq_Q", "iq_I", "sq_Q", "sq_S", "fq_Q", "fq_F", "gr_r", "gr_G"):
        np.testing.assert_array_equal(data[key], [0.0])
    assert data["gr_max"] == 0.0
    assert data["gr_argmax"] == 0.0
    assert len(data["chi_Q"]) == 50


def test_data_keys_give_arrays_prefix_index_dims() -> None:
    keys = pdfstream_data_keys(pdfstream_event_data(_reduced(with_pdf=True)))

    assert keys["chi_Q"]["dims"] == ["chi_index"]
    assert keys["gr_G"]["dims"] == ["gr_index"]
    assert keys["chi_Q"]["shape"] == [50]
    assert keys["chi_max"] == {
        "dtype": "number",
        "dtype_numpy": np.dtype(float).str,
        "shape": [],
        "source": "pdf_auto.analysis",
    }


def test_start_metadata_marks_the_writer_and_keeps_scalars_only() -> None:
    start = {"uid": "an-1", "time": 0.0, "original_run_uid": "raw-1"}
    extra = pdfstream_start_metadata(start, _reduced(with_pdf=True))

    assert extra["reduced_by"] == "pdf-auto"
    assert extra["sample_name"] == "Ni"
    assert extra["readable_time"]
    assert extra["pdf_auto"]["detector"] == "pilatus1"
    assert extra["pdf_auto"]["stitched"] is True
    assert "integration_md" not in extra["pdf_auto"]


def test_start_metadata_keeps_an_existing_sample_name() -> None:
    start = {"uid": "an-1", "time": 0.0, "sample_name": "from-start"}

    assert "sample_name" not in pdfstream_start_metadata(start, _reduced(False))


@pytest.mark.parametrize(
    ("detector", "selected"),
    [("pilatus1", True), ("Pilatus-1", True), ("pe1c", False), (None, False)],
)
def test_detector_selection_is_a_case_insensitive_substring(
    detector: str | None, selected: bool
) -> None:
    assert detector_selected(detector, ("pilatus",)) is selected


def test_tiled_write_config_defaults(tmp_path: Path) -> None:
    ini = tmp_path / "empty.ini"
    ini.write_text("")

    assert read_tiled_write_config(str(ini)) == TiledWriteConfig()


@pytest.mark.parametrize(
    "ini",
    [
        REPOSITORY_ROOT / "pdf_auto_config.ini",
        REPOSITORY_ROOT / "src" / "pdf_auto" / "data" / "pdf_auto_config.ini",
    ],
)
def test_both_inis_write_pilatus_to_pdf_sandbox(ini: Path) -> None:
    config = read_tiled_write_config(str(ini))

    assert config.namespace == "pdf"
    assert config.catalog == "sandbox"
    assert config.detectors == ("pilatus",)
    assert config.api_key_env == "TILED_PDF_SANDBOX_API_KEY"
