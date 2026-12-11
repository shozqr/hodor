"""Kamera okuma iş parçacığı.

Kameradan sürekli kare okur ve en son kareyi saklar. Kamera çıkarılırsa / açılamazsa
2 saniyede bir yeniden dener; kaynak arayüzden değiştirilince yeniden başlar.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from typing import Any

import cv2
import numpy as np

from . import devices

log = logging.getLogger(__name__)


class Camera:
    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._frame: np.ndarray | None = None
        self._frame_id = 0
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._config: tuple[str, int, int] | None = None
        self.status: dict[str, Any] = {"state": "stopped", "source": None, "error": None,
                                       "width": None, "height": None, "fps": 0.0}

    # ------------------------------------------------------------------ kontrol
    def configure(self, source: str, width: int, height: int) -> None:
        config = (str(source).strip() or "auto", int(width), int(height))
        if config == self._config and self._thread and self._thread.is_alive():
            return
        self.stop()
        self._config = config
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(config, self._stop),
                                        name="camera", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._thread = None
        with self._cond:
            self._frame = None
            self._cond.notify_all()
        self.status.update(state="stopped", fps=0.0)

    def wait_frame(self, last_id: int, timeout: float = 1.0) -> tuple[np.ndarray | None, int]:
        """last_id'den daha yeni bir kare gelene kadar bekler."""
        with self._cond:
            self._cond.wait_for(lambda: self._frame_id != last_id and self._frame is not None,
                                timeout=timeout)
            if self._frame is None or self._frame_id == last_id:
                return None, last_id
            return self._frame, self._frame_id

    # ------------------------------------------------------------------ iç
    @staticmethod
    def _resolve(source: str) -> tuple[Any, int, bool]:
        """(VideoCapture argümanı, backend, dosya_mı) döndürür."""
        if source == "auto":
            dev = devices.first_capture_camera()
            if dev is None:
                raise FileNotFoundError("Görüntü yakalayabilen kamera bulunamadı (/dev/video*)")
            return dev, cv2.CAP_V4L2, False
        if source.isdigit():
            return int(source), cv2.CAP_V4L2, False
        if source.startswith("/dev/video"):
            return source, cv2.CAP_V4L2, False
        is_file = os.path.isfile(source)
        return source, cv2.CAP_ANY, is_file

    def _run(self, config: tuple[str, int, int], stop: threading.Event) -> None:
        source, width, height = config
        while not stop.is_set():
            cap = None
            try:
                arg, api, is_file = self._resolve(source)
                self.status.update(state="opening", source=str(arg), error=None)
                cap = cv2.VideoCapture(arg, api)
                if not cap.isOpened():
                    raise OSError(f"Kamera açılamadı: {arg}")
                if not is_file:
                    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
                    cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
                    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
                    cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)
                log.info("Kamera açıldı: %s", arg)
                self._read_loop(cap, stop, is_file)
            except Exception as exc:  # noqa: BLE001 - her türlü hatada yeniden dene
                self.status.update(state="error", error=str(exc), fps=0.0)
                log.warning("Kamera hatası: %s", exc)
            finally:
                if cap is not None:
                    cap.release()
            stop.wait(2.0)

    def _read_loop(self, cap: cv2.VideoCapture, stop: threading.Event, is_file: bool) -> None:
        file_delay = 1.0 / (cap.get(cv2.CAP_PROP_FPS) or 25.0) if is_file else 0.0
        failures = 0
        t0, n = time.monotonic(), 0
        while not stop.is_set():
            ok, frame = cap.read()
            if not ok or frame is None:
                if is_file:  # video dosyası bittiyse başa sar
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    continue
                failures += 1
                if failures > 20:
                    raise OSError("Kameradan görüntü alınamıyor (çıkarıldı mı?)")
                time.sleep(0.05)
                continue
            failures = 0
            with self._cond:
                self._frame = frame
                self._frame_id += 1
                self._cond.notify_all()
            n += 1
            now = time.monotonic()
            if self.status["state"] != "running":
                h, w = frame.shape[:2]
                self.status.update(state="running", error=None, width=w, height=h)
            if now - t0 >= 1.0:
                h, w = frame.shape[:2]
                self.status.update(state="running", error=None, width=w, height=h,
                                   fps=round(n / (now - t0), 1))
                t0, n = now, 0
            if file_delay:
                time.sleep(file_delay)
