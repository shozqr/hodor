"""Canlı görüntü üzerine kutu / iskelet / durum şeridi çizimi.

OpenCV'nin yazı tipleri yalnızca ASCII desteklediği için Türkçe karakterler sadeleştirilir
(arayüzün kendisi Türkçe karakterleri doğru gösterir).
"""
from __future__ import annotations

import cv2
import numpy as np

from .face import FaceObs
from .gesture import HAND_CONNECTIONS, HandObs, pct

_TR = str.maketrans("çğıöşüÇĞİÖŞÜâîû", "cgiosuCGIOSUaiu")
FONT = cv2.FONT_HERSHEY_SIMPLEX

GREEN = (80, 200, 80)
RED = (70, 70, 230)
YELLOW = (40, 200, 230)
BLUE = (230, 160, 60)
WHITE = (255, 255, 255)
BANNER_H = 34
GREY = (160, 160, 160)


def ascii_tr(text: str) -> str:
    return text.translate(_TR).encode("ascii", "replace").decode()


def _label(img: np.ndarray, text: str, x: int, y: int, color, scale: float = 0.55) -> None:
    text = ascii_tr(text)
    (tw, th), base = cv2.getTextSize(text, FONT, scale, 1)
    y = max(BANNER_H + th + 8, y)  # üst durum şeridinin altında kalsın
    cv2.rectangle(img, (x, y - th - 6), (x + tw + 6, y + base - 2), color, -1)
    cv2.putText(img, text, (x + 3, y - 4), FONT, scale, (20, 20, 20), 1, cv2.LINE_AA)


def draw_face(img: np.ndarray, face: FaceObs, primary: bool) -> None:
    x, y, w, h = face.box
    color = GREEN if face.user_id else RED
    cv2.rectangle(img, (x, y), (x + w, y + h), color, 3 if primary else 1)
    name = face.user_name if face.user_id else "Taninmiyor"
    # Yüz etiketi kutunun altına (el etiketi elin üstünde; yan yana olunca çakışmasınlar)
    _label(img, f"{name}  {pct(face.similarity)}", x, y + h + 22, color)


def draw_hand(img: np.ndarray, hand: HandObs, label: str, color) -> None:
    pts = hand.points.astype(int)
    for a, b in HAND_CONNECTIONS:
        cv2.line(img, tuple(pts[a]), tuple(pts[b]), color, 2, cv2.LINE_AA)
    for p in pts:
        cv2.circle(img, tuple(p), 3, WHITE, -1, cv2.LINE_AA)
    x, y, _, _ = hand.bbox
    _label(img, label, x, y - 6, color)


def draw_banner(img: np.ndarray, text: str, color) -> None:
    h, w = img.shape[:2]
    overlay = img.copy()
    cv2.rectangle(overlay, (0, 0), (w, BANNER_H), color, -1)
    cv2.addWeighted(overlay, 0.75, img, 0.25, 0, img)
    cv2.putText(img, ascii_tr(text), (10, 24), FONT, 0.65, (15, 15, 15), 2, cv2.LINE_AA)


def draw_progress(img: np.ndarray, frac: float, color) -> None:
    h, w = img.shape[:2]
    frac = max(0.0, min(1.0, frac))
    cv2.rectangle(img, (0, h - 10), (w, h), (40, 40, 40), -1)
    cv2.rectangle(img, (0, h - 10), (int(w * frac), h), color, -1)


def placeholder(title: str, subtitle: str = "", size: tuple[int, int] = (640, 480)) -> np.ndarray:
    w, h = size
    img = np.full((h, w, 3), 38, np.uint8)
    cv2.putText(img, ascii_tr(title), (30, h // 2 - 10), FONT, 1.0, (200, 200, 200), 2, cv2.LINE_AA)
    # uzun hata mesajını satırlara böl
    words, line, y = ascii_tr(subtitle).split(), "", h // 2 + 30
    for word in words:
        if len(line) + len(word) > 60:
            cv2.putText(img, line, (30, y), FONT, 0.5, GREY, 1, cv2.LINE_AA)
            line, y = "", y + 22
        line += word + " "
    if line:
        cv2.putText(img, line, (30, y), FONT, 0.5, GREY, 1, cv2.LINE_AA)
    return img


def hand_preview(frame: np.ndarray, hand: HandObs, height: int = 160) -> np.ndarray:
    """Hareket kaydı için el bölgesinin iskelet çizili küçük resmi."""
    img = frame.copy()
    draw_hand(img, hand, "", BLUE)
    x, y, w, h = hand.bbox
    m = int(max(w, h) * 0.25) + 10
    H, W = img.shape[:2]
    x0, y0, x1, y1 = max(0, x - m), max(0, y - m), min(W, x + w + m), min(H, y + h + m)
    crop = img[y0:y1, x0:x1]
    if crop.size == 0:
        crop = img
    scale = height / crop.shape[0]
    return cv2.resize(crop, (max(1, int(crop.shape[1] * scale)), height))
