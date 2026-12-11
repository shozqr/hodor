"""Yapay zeka model dosyalarını indirir (yüz tespiti, yüz tanıma, el iskeleti).

Kullanım:
    python scripts/download_models.py            # ./models klasörüne indirir
    python scripts/download_models.py /opt/models

Modeller git deposuna eklenmez (.gitignore); Docker imajı oluşturulurken otomatik indirilir.
"""
from __future__ import annotations

import hashlib
import sys
import urllib.request
from pathlib import Path

MODELS = {
    # OpenCV Zoo - YuNet yüz tespit modeli (~230 KB)
    "face_detection_yunet_2023mar.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/face_detection_yunet_2023mar.onnx",
    # OpenCV Zoo - SFace yüz tanıma (embedding) modeli (~37 MB)
    "face_recognition_sface_2021dec.onnx":
        "https://github.com/opencv/opencv_zoo/raw/main/models/face_recognition_sface/face_recognition_sface_2021dec.onnx",
    # Google MediaPipe - el iskeleti (21 nokta) + 7 hazır hareket sınıflandırıcısı (~8.4 MB)
    "gesture_recognizer.task":
        "https://storage.googleapis.com/mediapipe-models/gesture_recognizer/gesture_recognizer/float16/latest/gesture_recognizer.task",
}


def download(url: str, dest: Path) -> None:
    tmp = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "model-downloader"})
    with urllib.request.urlopen(req, timeout=120) as resp, open(tmp, "wb") as f:
        while chunk := resp.read(1 << 16):
            f.write(chunk)
    # Git LFS işaretçi dosyası (birkaç yüz bayt metin) indiyse hata ver
    if tmp.stat().st_size < 10_000:
        head = tmp.read_bytes()[:200]
        tmp.unlink()
        raise RuntimeError(f"{dest.name}: beklenmeyen küçük dosya indi: {head!r}")
    tmp.replace(dest)


def main() -> int:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent / "models"
    target.mkdir(parents=True, exist_ok=True)
    for name, url in MODELS.items():
        dest = target / name
        if dest.exists() and dest.stat().st_size > 10_000:
            print(f"[var]    {name}")
            continue
        print(f"[indir]  {name} ...", flush=True)
        download(url, dest)
        digest = hashlib.sha256(dest.read_bytes()).hexdigest()[:16]
        print(f"         {dest.stat().st_size / 1e6:.1f} MB  sha256:{digest}")
    print(f"Modeller hazır: {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
