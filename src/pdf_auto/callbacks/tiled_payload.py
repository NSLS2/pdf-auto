"""Pure helpers that turn a ``reduced`` event into a pdfstream-style analysis run.

This module is import-safe off-beamline (only ``numpy`` and the standard
library). :mod:`pdf_auto.callbacks.tiled_writer` uses it to write Pilatus
reductions to Tiled in the same layout that the pdfstream servers already write
Perkin Elmer reductions in (``pdfstream`` ``v0.5.x``, written to the beamline's
``sandbox`` catalog by the ansible ``pdfstream_servers`` role's Tiled inserter),
so both detectors' I(Q) can be read the same way.

The layout, copied from pdfstream's ``process_data``:

- one event in stream ``primary`` with all fifteen keys ``chi_2theta``,
  ``chi_Q``, ``chi_I``, ``chi_max``, ``chi_argmax``, ``iq_Q``, ``iq_I``,
  ``sq_Q``, ``sq_S``, ``fq_Q``, ``fq_F``, ``gr_r``, ``gr_G``, ``gr_max`` and
  ``gr_argmax``; whatever was not computed is ``[0.]`` (``0.`` for scalars);
- ``iq_*``, ``sq_*``, ``fq_*`` and ``gr_*`` are filled only when the PDF
  transformation ran; an XRD run carries only ``chi_*``;
- pdfstream's names are kept as they are, including that ``chi_max`` is the Q at
  the highest intensity and ``chi_argmax`` that intensity, while ``gr_max`` is
  the highest G(r) and ``gr_argmax`` the r where it occurs;
- no images: pdfstream's inserter strips them before writing.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from configparser import ConfigParser
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import numpy as np

#: Stream name of pdfstream's analysis events.
PDFSTREAM_STREAM_NAME = "primary"

#: Array keys of a pdfstream analysis event, in pdfstream's order.
PDFSTREAM_ARRAY_KEYS = (
    "chi_2theta",
    "chi_Q",
    "chi_I",
    "iq_Q",
    "iq_I",
    "sq_Q",
    "sq_S",
    "fq_Q",
    "fq_F",
    "gr_r",
    "gr_G",
)

#: Scalar keys of a pdfstream analysis event.
PDFSTREAM_SCALAR_KEYS = ("chi_max", "chi_argmax", "gr_max", "gr_argmax")

#: Value of the ``reduced_by`` start key on runs this package writes.
REDUCED_BY = "pdf-auto"

#: Scalars copied from the ``reduced`` event into the start document's
#: ``pdf_auto`` metadata, so a reader can tell how the run was reduced.
_PROVENANCE_KEYS = (
    "raw_uid",
    "acq_mode",
    "sample_name",
    "detector",
    "poni_file",
    "mask_file",
    "stitched",
    "temperature",
    "temperature_unit",
    "bgscale",
    "backgroundfile",
)


@dataclass(frozen=True)
class TiledWriteConfig:
    """Settings of the ``[TILED WRITE]`` INI section."""

    uri: str = "https://tiled.nsls2.bnl.gov"
    namespace: str = "pdf"
    catalog: str = "sandbox"
    api_key_env: str = "TILED_PDF_SANDBOX_API_KEY"
    detectors: tuple[str, ...] = ("pilatus",)


def read_tiled_write_config(ini_config: str) -> TiledWriteConfig:
    """Read ``[TILED WRITE]`` from ``ini_config``; missing keys keep defaults.

    ``detectors`` is a comma-separated list of names matched, case-insensitively,
    as substrings of the reduced run's detector name.
    """
    parser = ConfigParser()
    parser.read(ini_config)
    default = TiledWriteConfig()
    section = "TILED WRITE"
    detectors = parser.get(section, "detectors", fallback=",".join(default.detectors))
    return TiledWriteConfig(
        uri=parser.get(section, "uri", fallback=default.uri),
        namespace=parser.get(section, "namespace", fallback=default.namespace),
        catalog=parser.get(section, "catalog", fallback=default.catalog),
        api_key_env=parser.get(section, "api_key_env", fallback=default.api_key_env),
        detectors=tuple(d.strip() for d in detectors.split(",") if d.strip()),
    )


def detector_selected(detector: Any, patterns: Sequence[str]) -> bool:
    """Return whether ``detector`` matches one of ``patterns`` (substring, any case)."""
    name = str(detector or "").lower()
    return any(pattern.lower() in name for pattern in patterns)


def _placeholder() -> np.ndarray:
    return np.array([0.0])


def _pair(pdf_arrays: Mapping[str, Any] | None, out_type: str) -> tuple[Any, Any]:
    """Return the ``(x, y)`` of one PDFgetX output, or placeholders."""
    if pdf_arrays and out_type in pdf_arrays:
        xy = np.asarray(pdf_arrays[out_type], dtype=float)
        return xy[0], xy[1]
    return _placeholder(), _placeholder()


def pdfstream_event_data(reduced: Mapping[str, Any]) -> dict[str, Any]:
    """Map one ``reduced`` event's ``data`` to a pdfstream analysis event's ``data``.

    ``reduced`` is the ``data`` built by
    :func:`pdf_auto.callbacks.analysis_stream.analysis_event_data`: ``q``, ``iq``
    and ``tth`` from the integration, and ``pdf_arrays`` (``{out_type: (2, N)}``)
    when the PDF transformation ran.
    """
    q = np.asarray(reduced["q"], dtype=float)
    intensity = np.asarray(reduced["iq"], dtype=float)
    tth = np.asarray(reduced["tth"], dtype=float)
    peak = int(np.argmax(intensity))

    data: dict[str, Any] = {
        "chi_2theta": tth,
        "chi_Q": q,
        "chi_I": intensity,
        "chi_max": float(q[peak]),
        "chi_argmax": float(intensity[peak]),
        "iq_Q": _placeholder(),
        "iq_I": _placeholder(),
        "gr_max": 0.0,
        "gr_argmax": 0.0,
    }

    pdf_arrays = reduced.get("pdf_arrays")
    data["sq_Q"], data["sq_S"] = _pair(pdf_arrays, "sq")
    data["fq_Q"], data["fq_F"] = _pair(pdf_arrays, "fq")
    data["gr_r"], data["gr_G"] = _pair(pdf_arrays, "gr")
    if pdf_arrays:
        data["iq_Q"], data["iq_I"] = q, intensity
        if "gr" in pdf_arrays:
            gr_peak = int(np.argmax(data["gr_G"]))
            data["gr_max"] = float(data["gr_G"][gr_peak])
            data["gr_argmax"] = float(data["gr_r"][gr_peak])
    return data


def pdfstream_data_keys(data: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """Return the descriptor ``data_keys`` for :func:`pdfstream_event_data` output.

    Arrays get ``dims`` ``("<prefix>_index",)``, as pdfstream's Tiled inserter
    sets them, so each 1D result reads back as its own indexed array.
    """
    keys: dict[str, dict[str, Any]] = {}
    for key, value in data.items():
        if np.ndim(value):
            keys[key] = {
                "dtype": "array",
                "dtype_numpy": np.asarray(value).dtype.str,
                "shape": list(np.shape(value)),
                "dims": [f"{key.split('_', 1)[0]}_index"],
                "source": "pdf_auto.analysis",
            }
        else:
            keys[key] = {
                "dtype": "number",
                "dtype_numpy": np.dtype(float).str,
                "shape": [],
                "source": "pdf_auto.analysis",
            }
    return keys


def pdfstream_start_metadata(
    start: Mapping[str, Any], reduced: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the start-document keys to add to the analysis run's start.

    ``start`` is the analysis start re-emitted by the dispatcher (the raw start
    with a new ``uid`` and ``original_run_uid``); this adds pdfstream's
    ``sample_name`` default and ``readable_time``, ``reduced_by``, and the
    reduction's scalars under ``pdf_auto``.
    """
    extra: dict[str, Any] = {
        "reduced_by": REDUCED_BY,
        "pdf_auto": {
            key: reduced[key]
            for key in _PROVENANCE_KEYS
            if key in reduced and isinstance(reduced[key], str | int | float | bool)
        },
    }
    if "sample_name" not in start:
        extra["sample_name"] = reduced.get("sample_name") or "unnamed_sample"
    if "readable_time" not in start and "time" in start:
        extra["readable_time"] = datetime.fromtimestamp(start["time"]).strftime(
            "%Y%m%d-%H%M%S"
        )
    return extra
