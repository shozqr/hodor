"""Yüz tespiti (YuNet) ve yüz tanıma (SFace).

Her yüz için SFace modeli 128 boyutlu bir "embedding" vektörü üretir. Vektörler birim
uzunluğa normalize edildiğinden iki yüzün benzerliği basitçe iç çarpımdır (kosinüs
benzerliği, -1..1). SFace için önerilen eşik ~0.363'tür; üstü "aynı kişi" sayılır.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import cv2
import numpy as np

YUNET_FILE = "face_detection_yunet_2023mar.onnx"
SFACE_FILE = "face_recognition_sface_2021dec.onnx"
EMBED_DIM = 128


@dataclass
class FaceObs:
    box: tuple[int, int, int, int]          # x, y, w, h
    det_score: float
    row: np.ndarray                          # YuNet ham çıktısı (15 değer: kutu + 5 nokta + skor)
    embedding: np.ndarray | None = None
    aligned: np.ndarray | None = None        # 112x112 hizalanmış yüz (kayıt önizlemesi için)
    user_id: str | None = None
    user_name: str | None = None
    similarity: float = 0.0
    candidates: list[tuple[str, float]] = field(default_factory=list)

    @property
    def area(self) -> int:
        return self.box[2] * self.box[3]


class FaceAnalyzer:
    def __init__(self, models_dir: Path, det_threshold: float = 0.85):
        yunet = Path(models_dir) / YUNET_FILE
        sface = Path(models_dir) / SFACE_FILE
        for f in (yunet, sface):
            if not f.exists():
                raise FileNotFoundError(f"Model dosyası yok: {f} (python scripts/download_models.py)")
        self.detector = cv2.FaceDetectorYN.create(str(yunet), "", (320, 320), det_threshold, 0.3, 50)
        self.recognizer = cv2.FaceRecognizerSF.create(str(sface), "")
        self._size: tuple[int, int] | None = None

    def detect(self, img: np.ndarray, min_size: int = 40) -> list[FaceObs]:
        h, w = img.shape[:2]
        if self._size != (w, h):
            self.detector.setInputSize((w, h))
            self._size = (w, h)
        _, faces = self.detector.detect(img)
        if faces is None:
            return []
        out = []
        for row in faces:
            x, y, bw, bh = (int(v) for v in row[:4])
            if bw < min_size or bh < min_size:
                continue
            out.append(FaceObs(box=(x, y, bw, bh), det_score=float(row[14]), row=row))
        out.sort(key=lambda f: f.area, reverse=True)  # en büyük (en yakın) yüz önce
        return out

    def embed(self, img: np.ndarray, face: FaceObs) -> FaceObs:
        aligned = self.recognizer.alignCrop(img, face.row)
        feat = self.recognizer.feature(aligned).flatten().astype(np.float32)
        norm = float(np.linalg.norm(feat)) or 1.0
        face.embedding = feat / norm
        face.aligned = aligned
        return face


class FaceIndex:
    """Kayıtlı yüz vektörleri; en benzer kişiyi bulur."""

    def __init__(self) -> None:
        self.matrix = np.zeros((0, EMBED_DIM), np.float32)
        self.owners: list[str] = []
        self.names: dict[str, str] = {}

    @classmethod
    def from_users(cls, users: list[dict]) -> "FaceIndex":
        idx = cls()
        vecs: list[list[float]] = []
        for u in users:
            uid = str(u["_id"])
            idx.names[uid] = u["name"]
            for f in u.get("faces", []):
                emb = f.get("embedding")
                if emb and len(emb) == EMBED_DIM:
                    vecs.append(emb)
                    idx.owners.append(uid)
        if vecs:
            m = np.asarray(vecs, np.float32)
            m /= np.linalg.norm(m, axis=1, keepdims=True) + 1e-9
            idx.matrix = m
        return idx

    def __len__(self) -> int:
        return len(self.owners)

    def match(self, emb: np.ndarray) -> list[tuple[str, float]]:
        """Kişi başına en yüksek benzerlik, büyükten küçüğe: [(user_id, skor), ...]"""
        if not self.owners:
            return []
        sims = self.matrix @ emb
        best: dict[str, float] = {}
        for uid, s in zip(self.owners, sims):
            if s > best.get(uid, -2.0):
                best[uid] = float(s)
        return sorted(best.items(), key=lambda kv: kv[1], reverse=True)
