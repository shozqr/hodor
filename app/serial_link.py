"""STM32 (NUCLEO-G491RE) ile seri port haberleşmesi.

Protokol satır tabanlı ASCII'dir (115200 8N1), ayrıntısı firmware/README.md'de:
    PC -> MCU : PING | OPEN <ms> | CLOSE | DENY | STATUS | BEEP [Hz] [ms]
    MCU -> PC : PONG ... | OK ... | STATUS ... | ERR ...   (komut cevabı)
                EVT BOOT | EVT BUTTON | EVT DOOR OPEN | EVT DOOR CLOSED  (kendiliğinden olay)

Bir yönetici iş parçacığı portu açar, satırları okur, olayları geri çağırma fonksiyonuna
iletir; kart çıkarılırsa 2 sn'de bir yeniden bağlanmayı dener. Kart yokken denemek için
port olarak "sim" seçilirse yazılımsal bir MCU benzetimi kullanılır.
"""
from __future__ import annotations

import itertools
import logging
import queue
import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Callable

import serial

from . import devices

log = logging.getLogger(__name__)


class SerialNotConnected(RuntimeError):
    pass


class SimulatedMCU:
    """Gerçek kart yerine kullanılabilecek, firmware ile aynı protokolü konuşan benzetim."""

    VERSION = "1.1-sim"

    def __init__(self) -> None:
        self._out = bytearray()
        self._cond = threading.Condition()
        self._door_timer: threading.Timer | None = None
        self.door_open = False
        self._t0 = time.monotonic()
        self._inbuf = b""
        self.is_open = True
        self._emit(f"EVT BOOT v{self.VERSION}")

    # pyserial ile uyumlu arayüz ------------------------------------------------
    def write(self, data: bytes) -> int:
        self._inbuf += data
        while b"\n" in self._inbuf:
            line, self._inbuf = self._inbuf.split(b"\n", 1)
            self._handle(line.decode(errors="replace").strip())
        return len(data)

    @property
    def in_waiting(self) -> int:
        return len(self._out)

    def read(self, size: int = 1) -> bytes:
        with self._cond:
            if not self._out:
                self._cond.wait(timeout=0.2)
            data = bytes(self._out[:max(size, len(self._out))])
            del self._out[:len(data)]
            return data

    def close(self) -> None:
        self.is_open = False
        if self._door_timer:
            self._door_timer.cancel()

    # benzetim -----------------------------------------------------------------
    def _emit(self, line: str) -> None:
        with self._cond:
            self._out += (line + "\r\n").encode()
            self._cond.notify_all()

    def _close_door(self) -> None:
        if self.door_open:
            self.door_open = False
            self._emit("EVT DOOR CLOSED")

    def _handle(self, line: str) -> None:
        parts = line.upper().split()
        if not parts:
            return
        cmd, args = parts[0], parts[1:]
        if cmd == "PING":
            self._emit(f"PONG KAPI-SIM v{self.VERSION}")
        elif cmd == "OPEN":
            ms = int(args[0]) if args and args[0].isdigit() else 3000
            ms = max(100, min(30000, ms))
            self._emit(f"OK OPEN {ms}")
            if self._door_timer:
                self._door_timer.cancel()
            if not self.door_open:
                self.door_open = True
                self._emit("EVT DOOR OPEN")
            self._door_timer = threading.Timer(ms / 1000, self._close_door)
            self._door_timer.daemon = True
            self._door_timer.start()
        elif cmd == "CLOSE":
            self._emit("OK CLOSE")
            if self._door_timer:
                self._door_timer.cancel()
            self._close_door()
        elif cmd == "DENY":
            self._emit("OK DENY")
        elif cmd == "BEEP":
            # firmware'deki strtoul gibi: sayı değilse 0 olur, sonra sınırlara kırpılır
            nums = [int(a) if a.isdigit() else 0 for a in args[:2]]
            hz = max(50, min(10000, nums[0])) if nums else 2000
            ms = max(10, min(5000, nums[1])) if len(nums) > 1 else 200
            self._emit(f"OK BEEP {hz} {ms}")
        elif cmd == "STATUS":
            up = int(time.monotonic() - self._t0)
            self._emit(f"STATUS DOOR={int(self.door_open)} REMAIN=0 UPTIME={up}")
        else:
            self._emit(f"ERR UNKNOWN {cmd}")


class SerialLink:
    RECONNECT_S = 2.0

    def __init__(self, on_event: Callable[[str], None] | None = None) -> None:
        self.on_event = on_event
        self._port_setting = "none"
        self._baud = 115200
        self._ser: Any = None
        self._cmd_lock = threading.Lock()
        self._resp_q: queue.Queue[str] = queue.Queue()
        self._reconnect = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._seq = itertools.count(1)
        self.traffic: deque[dict[str, Any]] = deque(maxlen=300)
        self.door_open: bool | None = None
        self.status: dict[str, Any] = {"state": "disabled", "port": None, "firmware": None,
                                       "error": None, "setting": "none", "baud": 115200}

    # ------------------------------------------------------------------ kontrol
    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._manager, name="serial", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._reconnect.set()
        if self._thread:
            self._thread.join(timeout=3)

    def configure(self, port: str, baud: int) -> None:
        port = (port or "none").strip()
        if port == self._port_setting and baud == self._baud:
            return
        self._port_setting, self._baud = port, int(baud)
        self.status.update(setting=port, baud=int(baud))
        self._reconnect.set()  # okuma döngüsünden çık, yeni ayarla bağlan

    @property
    def connected(self) -> bool:
        return self.status["state"] == "connected"

    # ------------------------------------------------------------------ komutlar
    def command(self, line: str, timeout: float = 1.0) -> str:
        """Komutu gönderir ve cevap satırını (EVT olmayan ilk satır) döndürür."""
        line = line.strip()
        if not line:
            raise ValueError("Boş komut")
        with self._cmd_lock:
            ser = self._ser
            if ser is None or not self.connected:
                raise SerialNotConnected("STM32 bağlı değil")
            while not self._resp_q.empty():  # eski / sahipsiz cevapları at
                self._resp_q.get_nowait()
            self._log("tx", line)
            try:
                ser.write((line + "\n").encode())
            except (serial.SerialException, OSError) as exc:
                self._reconnect.set()
                raise SerialNotConnected(f"Yazma hatası: {exc}") from exc
            try:
                return self._resp_q.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError(f"STM32 '{line}' komutuna {timeout:.1f} sn içinde cevap vermedi")

    def open_door(self, ms: int) -> str:
        return self.command(f"OPEN {int(ms)}")

    def close_door(self) -> str:
        return self.command("CLOSE")

    def deny(self) -> str:
        return self.command("DENY")

    def traffic_since(self, after: int = 0) -> list[dict[str, Any]]:
        return [t for t in list(self.traffic) if t["seq"] > after]

    # ------------------------------------------------------------------ iç
    def _log(self, direction: str, line: str) -> None:
        self.traffic.append({"seq": next(self._seq), "dir": direction, "line": line,
                             "ts": datetime.now(timezone.utc).isoformat()})

    def _manager(self) -> None:
        while not self._stop.is_set():
            self._reconnect.clear()
            setting, baud = self._port_setting, self._baud
            if setting.lower() in ("", "none", "off", "kapali"):
                self.status.update(state="disabled", port=None, firmware=None, error=None)
                self._reconnect.wait()
                continue
            try:
                if setting.lower() == "sim":
                    port, ser = "sim", SimulatedMCU()
                else:
                    port = devices.find_stlink_port() if setting.lower() == "auto" else setting
                    if not port:
                        raise FileNotFoundError("ST-LINK seri portu bulunamadı (kart takılı mı?)")
                    self.status.update(state="connecting", port=port, error=None)
                    ser = serial.Serial(port, baud, timeout=0.2, write_timeout=1.0)
                    ser.reset_input_buffer()
                self._ser = ser
                self.status.update(state="connected", port=port, error=None, firmware=None)
                self._log("sys", f"Bağlandı: {port} @ {baud}")
                log.info("Seri port bağlandı: %s @ %d", port, baud)
                self._poll_info()
                self._read_loop(ser)
            except Exception as exc:  # noqa: BLE001
                if self.status.get("error") != str(exc):
                    self._log("sys", f"Hata: {exc}")
                    log.warning("Seri port: %s", exc)
                self.status.update(state="error", error=str(exc), firmware=None)
            finally:
                if self._ser is not None:
                    try:
                        self._ser.close()
                    except Exception:  # noqa: BLE001
                        pass
                    self._ser = None
                    self.door_open = None
                    if self.status["state"] == "connected":
                        self.status.update(state="disconnected")
                    self._log("sys", "Bağlantı kapandı")
            if not self._reconnect.is_set():
                self._reconnect.wait(self.RECONNECT_S)

    def _poll_info(self) -> None:
        """Bağlanınca sürümü ve kapı durumunu sor (cevabı okuma döngüsü işler)."""
        def worker() -> None:
            for cmd in ("PING", "STATUS"):
                try:
                    self.command(cmd, timeout=1.5)
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=worker, daemon=True).start()

    def _read_loop(self, ser: Any) -> None:
        buf = b""
        while not self._stop.is_set() and not self._reconnect.is_set():
            data = ser.read(ser.in_waiting or 1)  # zaman aşımı 0.2 sn
            if not data:
                continue
            buf += data
            while b"\n" in buf:
                raw, buf = buf.split(b"\n", 1)
                line = raw.decode(errors="replace").strip()
                if line:
                    self._handle_line(line)
            if len(buf) > 1024:  # satır sonu gelmeyen çöp veri
                buf = b""

    def _handle_line(self, line: str) -> None:
        self._log("rx", line)
        # Kart resetlenirken satır başına çöp bayt karışabilir ("EVT��EVT BOOT"): son olayı al
        idx = line.upper().rfind("EVT ")
        if idx > 0:
            line = line[idx:]
        upper = line.upper()
        if upper.startswith("EVT"):
            if upper.startswith("EVT DOOR OPEN"):
                self.door_open = True
            elif upper.startswith("EVT DOOR CLOSED"):
                self.door_open = False
            elif upper.startswith("EVT BOOT"):
                self.door_open = False
                self.status["firmware"] = None
                self._poll_info()  # kart yeniden başladı: sürümü ve durumu tekrar sor
            if self.on_event:
                try:
                    self.on_event(line)
                except Exception:  # noqa: BLE001
                    log.exception("Seri olay işleyicisi hata verdi")
            return
        if upper.startswith("PONG"):
            self.status["firmware"] = line[4:].strip()
        elif upper.startswith("STATUS"):
            for token in upper.split():
                if token.startswith("DOOR="):
                    self.door_open = token.endswith("1")
        self._resp_q.put(line)
