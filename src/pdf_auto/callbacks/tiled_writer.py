"""Write Pilatus reductions to Tiled in pdfstream's analysis-run layout.

``pdf-tiled`` is a fourth subscriber to the published ``reduced`` ZMQ stream,
next to ``pdf-save`` and ``pdf-plot``. For each analysis run whose reduced event
comes from a selected detector (``[TILED WRITE] detectors``, ``pilatus`` by
default) it writes one run to ``[TILED WRITE] uri`` / ``namespace`` /
``catalog`` (``pdf/sandbox`` by default): the dispatcher's analysis start (the
raw start with a new ``uid`` and ``original_run_uid``) plus ``reduced_by`` and
provenance, one ``primary`` event with pdfstream's keys
(:mod:`pdf_auto.callbacks.tiled_payload`), and a stop. Perkin Elmer runs are
left out by default because the pdfstream servers already write them there.

Runs with no reduced event (darks, skipped or failed runs) and runs from other
detectors are not written. The reducer and the files ``pdf-save`` writes are
unchanged.

The Tiled API key is read from the environment variable named by
``[TILED WRITE] api_key_env``, never from the INI.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import event_model
from bluesky.callbacks.core import CallbackBase
from bluesky.callbacks.zmq import RemoteDispatcher

from ..config import resolve_config_path
from .analysis_stream import ANALYSIS_STREAM_NAME
from .save_data import read_publish_config
from .tiled_payload import (
    PDFSTREAM_STREAM_NAME,
    TiledWriteConfig,
    detector_selected,
    pdfstream_data_keys,
    pdfstream_event_data,
    pdfstream_start_metadata,
    read_tiled_write_config,
)

Writer = Callable[[str, Mapping[str, Any]], Any]


class PDFStreamTiledWriter(CallbackBase):
    """Turn ``reduced`` analysis runs into pdfstream-style runs and write them.

    Parameters
    ----------
    writer:
        Called as ``writer(name, doc)`` for each document of a run to write,
        normally a :class:`bluesky_tiled_plugins.TiledWriter`.
    detectors:
        Detector-name substrings to write; other detectors' runs are skipped.
    """

    def __init__(self, writer: Writer, detectors: Sequence[str] = ("pilatus",)):
        super().__init__()
        self.writer = writer
        self.detectors = tuple(detectors)
        self._start: dict | None = None
        self._reduced_descriptors: set[str] = set()
        self._bundle: Any = None

    def start(self, doc):
        self._start = doc
        self._reduced_descriptors = set()
        self._bundle = None
        return doc

    def descriptor(self, doc):
        if doc.get("name") == ANALYSIS_STREAM_NAME:
            self._reduced_descriptors.add(doc["uid"])
        return doc

    def event(self, doc):
        if (
            self._start is None
            or doc.get("descriptor") not in self._reduced_descriptors
        ):
            return doc
        if self._bundle is not None:
            print(
                "\n*** [pdf-tiled] more than one reduced event in run "
                f"{self._start.get('uid')}; only the first is written. ***\n",
                flush=True,
            )
            return doc
        reduced = doc.get("data", {})
        detector = reduced.get("detector")
        if not detector_selected(detector, self.detectors):
            print(
                f"\n*** [pdf-tiled] skip {detector!r} run "
                f"(raw_uid={reduced.get('raw_uid')}); writing only "
                f"{list(self.detectors)}. ***\n",
                flush=True,
            )
            return doc
        try:
            self._write_start_and_event(reduced, doc.get("time"))
        except Exception as err:  # keep the subscriber alive for the next run
            self._bundle = None
            print(
                f"\n*** [pdf-tiled] FAILED to write raw_uid={reduced.get('raw_uid')}"
                f" to Tiled: {err!r} ***\n",
                flush=True,
            )
        return doc

    def stop(self, doc):
        bundle, start = self._bundle, self._start
        self._start, self._bundle, self._reduced_descriptors = None, None, set()
        if bundle is None or start is None:
            return doc
        try:
            stop = bundle.compose_stop(
                exit_status=doc.get("exit_status", "success"),
                reason=doc.get("reason", ""),
                time=doc.get("time"),
            )
            self.writer("stop", stop)
            print(
                "\n*** [pdf-tiled] wrote analysis run "
                f"{start['uid']} (original_run_uid="
                f"{start.get('original_run_uid')}) ***\n",
                flush=True,
            )
        except Exception as err:
            print(
                f"\n*** [pdf-tiled] FAILED to close run {start['uid']}: {err!r} ***\n",
                flush=True,
            )
        return doc

    def _write_start_and_event(self, reduced: dict, event_time: float | None) -> None:
        start = self._start
        assert start is not None
        metadata = {k: v for k, v in start.items() if k not in ("uid", "time")}
        metadata.update(pdfstream_start_metadata(start, reduced))
        bundle = event_model.compose_run(
            uid=start["uid"], time=start["time"], metadata=metadata
        )
        data = pdfstream_event_data(reduced)
        descriptor = bundle.compose_descriptor(
            name=PDFSTREAM_STREAM_NAME, data_keys=pdfstream_data_keys(data)
        )
        timestamp = event_time if event_time is not None else start["time"]
        event = descriptor.compose_event(
            data=data, timestamps={key: timestamp for key in data}, seq_num=1
        )
        self.writer("start", bundle.start_doc)
        self.writer("descriptor", descriptor.descriptor_doc)
        self.writer("event", event)
        self._bundle = bundle


def tiled_container(config: TiledWriteConfig):
    """Connect to ``config.uri`` and return ``[namespace][catalog]``.

    Raises ``RuntimeError`` naming the variable when the API key is not set.
    """
    from tiled.client import from_uri

    api_key = os.environ.get(config.api_key_env)
    if not api_key:
        raise RuntimeError(
            f"Set the {config.api_key_env} environment variable to a Tiled API key "
            f"that can write {config.namespace}/{config.catalog}."
        )
    client = from_uri(config.uri, api_key=api_key)
    return client[config.namespace][config.catalog]


def run_tiled_writer_zmq(
    ini_config: str | None = None,
    host: str | None = None,
    prefix: bytes | str | None = None,
    writer: Writer | None = None,
):
    """Run :class:`PDFStreamTiledWriter` against the published ``reduced`` stream.

    Subscribes to the proxy **OUT** socket (``subscribe_host`` in ``[PUBLISH
    TO]``) like ``pdf-save``. ``host``/``prefix`` override the INI; ``writer``
    replaces the Tiled writer (for testing).
    """
    ini_config = str(resolve_config_path(ini_config))
    print(f"\n*** [pdf-tiled] using INI: {ini_config} ***\n", flush=True)
    _publish_host, subscribe_host, ini_prefix = read_publish_config(ini_config)
    host = host or subscribe_host
    if prefix is None:
        prefix = ini_prefix
    elif isinstance(prefix, str):
        prefix = prefix.encode()

    config = read_tiled_write_config(ini_config)
    if writer is None:
        from bluesky_tiled_plugins import TiledWriter

        writer = TiledWriter(tiled_container(config))
    print(
        f"\n*** [pdf-tiled] writing {list(config.detectors)} runs to "
        f"{config.uri} {config.namespace}/{config.catalog} ***\n",
        flush=True,
    )

    rd = RemoteDispatcher(host, prefix=prefix, strict=True)
    rd.subscribe(PDFStreamTiledWriter(writer, config.detectors))
    print(
        f"\n*** [pdf-tiled] subscribed to {host} (prefix={prefix!r}); "
        "waiting for reduced documents ***\n",
        flush=True,
    )
    try:
        rd.start()
    except KeyboardInterrupt:
        print("\nExiting pdf-tiled ZMQ dispatcher", flush=True)
        return ()
