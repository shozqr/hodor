"""Sistemdeki kameraların ve seri portların listelenmesi (arayüzdeki seçim kutuları için)."""
from __future__ import annotations

import fcntl
import glob
import os
import re
import struct
from typing import Any

from serial.tools import list_ports

# linux/videodev2.h
_VIDIOC_QUERYCAP = 0x80685600          # _IOR('V', 0, struct v4l2_capability) -> 104 bayt
_V4L2_CAP_VIDEO_CAPTURE = 0x00000001
_V4L2_CAP_DEVICE_CAPS = 0x80000000

ST_VID = 0x0483  # STMicroelectronics (ST-LINK sanal COM portu)


def _v4l2_info(path: str) -> dict[str, Any]:
    """V4L2 ioctl ile cihazın gerçekten görüntü yakalayabildiğini kontrol eder.

    Dizüstü kameralar genelde iki düğüm açar (/dev/video0 = görüntü, /dev/video1 = metadata);
    yalnızca görüntü veren düğümü listelemek için gerekir.
    """
    info: dict[str, Any] = {"capture": None, "card": None, "driver": None}
    try:
        fd = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    except OSError as exc:
        info["error"] = exc.strerror
        return info
    try:
        buf = bytearray(104)
        fcntl.ioctl(fd, _VIDIOC_QUERYCAP, buf, True)
        driver, card, _bus, _ver, caps, dev_caps = struct.unpack_from("16s32s32sIII", buf)
        effective = dev_caps if caps & _V4L2_CAP_DEVICE_CAPS else caps
        info["capture"] = bool(effective & _V4L2_CAP_VIDEO_CAPTURE)
        info["card"] = card.split(b"\0", 1)[0].decode(errors="replace")
        info["driver"] = driver.split(b"\0", 1)[0].decode(errors="replace")
    except OSError as exc:
        info["error"] = exc.strerror
    finally:
        os.close(fd)
    return info


def list_cameras() -> list[dict[str, Any]]:
    cams = []
    paths = sorted(glob.glob("/dev/video*"), key=lambda p: int(re.sub(r"\D", "", p) or 0))
    for path in paths:
        name = None
        sys_name = f"/sys/class/video4linux/{os.path.basename(path)}/name"
        try:
            with open(sys_name, encoding="utf-8") as f:
                name = f.read().strip()
        except OSError:
            pass
        info = _v4l2_info(path)
        cams.append({
            "source": path,
            "name": name or info.get("card") or path,
            "capture": info["capture"],
            "error": info.get("error"),
        })
    return cams


def first_capture_camera() -> str | None:
    for cam in list_cameras():
        if cam["capture"]:
            return cam["source"]
    return None


def list_serial_ports() -> list[dict[str, Any]]:
    ports = []
    for p in sorted(list_ports.comports(), key=lambda p: p.device):
        if p.device.startswith("/dev/ttyS") and not p.vid:  # anakarttaki boş seri portlar
            continue
        ports.append({
            "device": p.device,
            "description": p.description if p.description != "n/a" else None,
            "manufacturer": p.manufacturer,
            "product": p.product,
            "vid": f"{p.vid:04x}" if p.vid else None,
            "pid": f"{p.pid:04x}" if p.pid else None,
            "serial_number": p.serial_number,
            "is_stlink": p.vid == ST_VID,
        })
    return ports


def find_stlink_port() -> str | None:
    """'auto' modunda: önce ST-LINK, yoksa ilk ttyACM/ttyUSB."""
    ports = list_serial_ports()
    for p in ports:
        if p["is_stlink"]:
            return p["device"]
    for p in ports:
        if p["device"].startswith(("/dev/ttyACM", "/dev/ttyUSB")):
            return p["device"]
    return None
