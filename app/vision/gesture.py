"""El hareketi (gesture) tanıma.

İki tür hareket desteklenir:

* **Hazır hareketler** (listeden seçilir, kayıt gerekmez): MediaPipe GestureRecognizer modelinin
  eğitilmiş sınıflandırıcısı 7 hareketi tanır (✌️ ✊ 🖐️ ☝️ 👍 👎 🤟). Güven skoru eşiği geçerse tanınmış sayılır.
* **Kaydedilen hareketler** (kullanıcının kendi tanımladıkları):
1. Aynı model eldeki 21 eklem noktasını da verir.
2. Noktalar bilekten (0) orta parmak köküne (9) olan mesafeyle ölçeklenir ve bileğe göre
   ötelenir -> elin kameraya uzaklığından ve görüntüdeki konumundan bağımsız 42 sayılık
   bir "özellik vektörü" elde edilir. Yön korunur (başparmak yukarı != aşağı).
3. Kullanıcı arayüzden bir hareketi kaydederken ~20 örnek vektör saklanır.
4. Her elin bir "şekli" çıkarılır: "TIMRP/abc" -> hangi parmaklar açık (başparmak, işaret, orta,
   yüzük, serçe) ve yan yana açık parmakların arası açık mı (işaret-orta, orta-yüzük, yüzük-serçe).
   Örnek: vulkan 🖖 = "01111/010" (başparmak yapışık, dört parmak açık, yalnızca orta-yüzük arası açık).
5. Hareketin imzası örneklerinden çıkarılır; canlı elin şekli imzaya uymuyorsa hareket aday olmaz.
6. İmzaya uyan hareketlerin örnekleri arasında en yakın komşu bulunur (k=1). Eğik tutulan el,
   karşılaştırmadan önce her örneğin duruşuna en fazla ±40° döndürülerek hizalanır (daha fazlası
   👍 ile 👎 gibi yönü farklı hareketleri karıştırırdı). Ortalama nokta mesafesi eşikten küçükse
   hareket tanınmış sayılır.
"""
from __future__ import annotations

import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import cv2
import mediapipe as mp
import numpy as np
from mediapipe.tasks.python import BaseOptions, vision

GESTURE_MODEL_FILE = "gesture_recognizer.task"
FEATURE_DIM = 42
GAP_DEG = 18.0            # yan yana iki açık parmağın arası bu açıdan büyükse "aralık" (1), değilse "bitişik" (0)
SIGNATURE_AGREE = 0.85    # başparmak / aralık biti örneklerin en az bu oranında aynıysa imzaya girer
FINGER_AXES = [(5, 8), (9, 12), (13, 16), (17, 20)]   # işaret..serçe: kök -> uç
GAP_NAMES = ["İşaret–Orta", "Orta–Yüzük", "Yüzük–Serçe"]
MAX_TILT_DEG = 40.0       # mesafe hesabından önce el en fazla bu kadar döndürülüp örneğe hizalanır
SIDE_MIN = 0.25           # görünen yüz ölçüsü bundan küçükse el yandan görünüyor sayılır ('?')

# MediaPipe'ın hazır hareketleri: model etiketi -> (Türkçe ad, emoji, açıklama)
BUILTIN_GESTURES: dict[str, tuple[str, str, str]] = {
    "Victory": ("Zafer işareti", "✌️", "İşaret ve orta parmak açık (V)"),
    "Closed_Fist": ("Yumruk", "✊", "Bütün parmaklar kapalı"),
    "Open_Palm": ("Açık el", "🖐️", "Beş parmak açık, avuç içi kameraya dönük"),
    "Pointing_Up": ("İşaret parmağı yukarı", "☝️", "Yalnızca işaret parmağı yukarıda"),
    "Thumb_Up": ("Başparmak yukarı", "👍", "Yumruk, başparmak yukarıda"),
    "Thumb_Down": ("Başparmak aşağı", "👎", "Yumruk, başparmak aşağıda"),
    "ILoveYou": ("Seni seviyorum", "🤟", "Başparmak, işaret ve serçe parmak açık"),
}

# Çizim için eklem bağlantıları
HAND_CONNECTIONS = [
    (0, 1), (1, 2), (2, 3), (3, 4),            # başparmak
    (0, 5), (5, 6), (6, 7), (7, 8),            # işaret
    (5, 9), (9, 10), (10, 11), (11, 12),       # orta
    (9, 13), (13, 14), (14, 15), (15, 16),     # yüzük
    (13, 17), (0, 17), (17, 18), (18, 19), (19, 20),  # serçe
]
FINGER_NAMES = ["Başparmak", "İşaret", "Orta", "Yüzük", "Serçe"]


@dataclass
class HandObs:
    points: np.ndarray        # (21, 2) piksel koordinatı
    handedness: str           # "Left" / "Right" (MediaPipe'ın tahmini)
    score: float
    features: np.ndarray      # (42,)
    pattern: str              # "01100" -> hangi parmaklar açık
    builtin: str | None = None        # hazır hareket etiketi (ör. "Victory"), yoksa None
    builtin_score: float = 0.0
    gaps: str = "---"         # "010" -> işaret-orta, orta-yüzük, yüzük-serçe arası açık mı ('-': parmak kapalı)
    side: str = "?"           # görünen yüz: 'R'/'L' = el dik tutulunca başparmak tarafı ekranda sağda/solda

    @property
    def shape(self) -> str:
        return f"{self.pattern}/{self.gaps}/{self.side}"

    @property
    def bbox(self) -> tuple[int, int, int, int]:
        x0, y0 = self.points.min(axis=0)
        x1, y1 = self.points.max(axis=0)
        return int(x0), int(y0), int(x1 - x0), int(y1 - y0)


def pct(value: float | None) -> str:
    """Benzerliği yüzde olarak yazar (Türkçe biçim: %83). Arayüzdeki bütün skorlar bu ölçektedir."""
    if value is None:
        return "-"
    return f"%{round(max(0.0, min(1.0, float(value))) * 100)}"


def distance_similarity(distance: float) -> float:
    """Kaydedilmiş hareket mesafesini benzerliğe çevirir: %100 − ortalama sapma (avuç boyu cinsinden)."""
    return max(0.0, 1.0 - float(distance))


@dataclass
class GestureMatch:
    gesture_id: str
    name: str
    distance: float
    second_distance: float | None
    pattern_ok: bool = True          # canlı elin şekli hareketin imzasına uyuyor mu
    signature: str | None = None     # hareketin şekil imzası, ör. "01111/010" ('*' = serbest)

    @property
    def similarity(self) -> float:
        return distance_similarity(self.distance)


@dataclass
class GestureHit:
    """Bu karede tanınan bir hareket (hazır veya kaydedilmiş)."""
    gesture_id: str
    name: str
    kind: str        # "builtin" | "custom"
    score: float     # builtin: güven (0-1, büyük iyi) | custom: mesafe (küçük iyi)

    @property
    def similarity(self) -> float:
        """Ekranda gösterilen ortak ölçek (0-1, büyük iyi)."""
        return self.score if self.kind == "builtin" else distance_similarity(self.score)


def hand_features(points: np.ndarray) -> np.ndarray:
    rel = points - points[0]
    scale = float(np.linalg.norm(rel[9])) or 1.0
    return (rel / scale).astype(np.float32).flatten()


def finger_pattern(points: np.ndarray) -> str:
    """Her parmak için açık(1)/kapalı(0): başparmak, işaret, orta, yüzük, serçe.

    Oranlara dayandığı için hem piksel noktalarında hem normalize özniteliklerde çalışır."""
    def d(a: int, b: int) -> float:
        return float(np.linalg.norm(points[a] - points[b]))

    bits = []
    # Başparmak: ucu serçe kökünden, başparmak kökünden belirgin şekilde uzaksa açık
    bits.append("1" if d(4, 17) > d(2, 17) * 1.25 and d(4, 5) > d(3, 5) else "0")
    for tip, pip in ((8, 6), (12, 10), (16, 14), (20, 18)):
        bits.append("1" if d(tip, 0) > d(pip, 0) * 1.1 else "0")
    return "".join(bits)


def finger_gaps(points: np.ndarray, pattern: str) -> str:
    """Yan yana iki açık parmağın (kök→uç doğrultuları) arasındaki açı GAP_DEG'den büyükse '1'.

    Açıya dayandığı için elin büyüklüğünden ve görüntüdeki dönüşünden bağımsızdır.
    Parmaklardan biri kapalıysa ara tanımsızdır: '-'."""
    dirs = [points[tip] - points[base] for base, tip in FINGER_AXES]
    out = []
    for i in range(3):
        if pattern[i + 1] != "1" or pattern[i + 2] != "1":
            out.append("-")
            continue
        a, b = dirs[i], dirs[i + 1]
        cos = float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b) + 1e-9))
        out.append("1" if np.degrees(np.arccos(np.clip(cos, -1.0, 1.0))) > GAP_DEG else "0")
    return "".join(out)


def side_value(points: np.ndarray) -> float:
    """Elin hangi yüzünün kameraya döndüğünün ölçüsü (aynı el için avuç içi ile el sırtında işareti terstir).

    Bilek→orta parmak kökü (elin "yukarısı") ile serçe kökü→işaret kökü (elin "enine") vektörlerinin
    çapraz çarpımı, avuç boyunun karesine bölünür. Düzlemdeki dönüşten ve elin büyüklüğünden bağımsızdır;
    el kameraya tam dönükken ±0.5..0.8, yandan görünürken 0'a yakındır."""
    up = points[9] - points[0]
    across = points[5] - points[17]
    norm = float(np.dot(up, up)) + 1e-9
    return float(up[0] * across[1] - up[1] * across[0]) / norm


def palm_side(points: np.ndarray) -> str:
    """'R': el dik tutulunca başparmak tarafı ekranda sağda, 'L': solda, '?': el yandan görünüyor."""
    v = side_value(points)
    return "R" if v > SIDE_MIN else "L" if v < -SIDE_MIN else "?"


def hand_shape(points: np.ndarray) -> str:
    """El şekli "TIMRP/abc/s": açık parmaklar + parmak araları + görünen yüz (ör. vulkan "01111/010/R")."""
    pattern = finger_pattern(points)
    return f"{pattern}/{finger_gaps(points, pattern)}/{palm_side(points)}"


def shape_signature(shapes: list[str]) -> str:
    """Kayıt örneklerinin şekillerinden hareket imzası; '*' karşılaştırılmayan (serbest) konumdur.

    * İşaret..serçe açık/kapalı: en sık görülen desen, her zaman zorunlu.
    * Başparmak, parmak araları ve görünen yüz: örneklerin en az %85'inde aynıysa zorunlu, değilse
      serbest (ör. kenardan bakınca kararsız kalan başparmak, kayıt sırasında dönen el)."""
    flat = [s.replace("/", "") for s in shapes]
    fingers = Counter(f[1:5] for f in flat).most_common(1)[0][0]
    out = []
    for pos in range(9):
        if 1 <= pos <= 4:
            out.append(fingers[pos - 1])
            continue
        value, count = Counter(f[pos] for f in flat).most_common(1)[0]
        out.append(value if value not in "-?" and count >= SIGNATURE_AGREE * len(flat) else "*")
    sig = "".join(out)
    return f"{sig[:5]}/{sig[5:8]}/{sig[8:]}"


def recording_warning(samples: list) -> str | None:
    """Kayıt örnekleri tutarsızsa (el döndü, parmaklar değişti) kullanıcıya gösterilecek uyarı."""
    if not samples:
        return None
    pts = [np.asarray(s, np.float32).reshape(-1, 2) for s in samples]
    n = len(pts)
    problems = []
    sides = Counter(palm_side(p) for p in pts)
    r, l, mid = sides.get("R", 0), sides.get("L", 0), sides.get("?", 0)
    if max(r, l) < SIGNATURE_AGREE * n:
        problems.append(f"el kayıt sırasında döndü (örneklerin %{round(100 * max(r, l) / n)}'i aynı yüzden, "
                        f"%{round(100 * min(r, l) / n)}'i öbür yüzden, %{round(100 * mid / n)}'i yandan görünüyor)")
    fingers = Counter(finger_pattern(p)[1:] for p in pts).most_common(1)[0][1]
    if fingers < SIGNATURE_AGREE * n:
        problems.append(f"parmaklar kayıt boyunca değişti (örneklerin yalnızca %{round(100 * fingers / n)}'i aynı)")
    if not problems:
        return None
    return ("Kayıt tutarsız: " + "; ".join(problems) + ". Hareket gevşek tanımlandı, benzer başka el "
            "şekilleri de bu hareket sayılabilir. Eli sabit tutup hareketi silip yeniden kaydetmeniz önerilir.")


def shape_fits(shape: str, signature: str) -> bool:
    return len(shape) == len(signature) and all(s in ("*", c) for c, s in zip(shape, signature))


def side_text(side: str, hand: str | None = None) -> str | None:
    """Görünen yüzün okunur hali. El (sol/sağ) biliniyorsa avuç içi / el sırtı olarak yazılır."""
    if side not in ("R", "L"):
        return None
    if hand in ("Left", "Right"):
        # Aynalı görüntüde sol avuç içi 'R', sağ avuç içi 'L' görünür.
        palm = (hand == "Left") == (side == "R")
        return "avuç içi kameraya dönük" if palm else "el sırtı kameraya dönük"
    return "başparmak tarafı ekranda " + ("sağda" if side == "R" else "solda")


def signature_text(signature: str | None, hand: str | None = None) -> str:
    """İmzayı okunur hale getirir: "başparmak kapalı · açık: İşaret, Orta, ... · Orta–Yüzük aralık"."""
    if not signature or "/" not in signature:
        return "-"
    fingers, gaps, *rest = signature.split("/")
    parts = []
    if fingers[0] != "*":
        parts.append("başparmak " + ("açık" if fingers[0] == "1" else "kapalı"))
    open_fingers = [FINGER_NAMES[i] for i in range(1, 5) if fingers[i] == "1"]
    parts.append(("açık: " + ", ".join(open_fingers)) if open_fingers else "dört parmak kapalı")
    gap_parts = [f"{GAP_NAMES[i]} {'aralık' if gaps[i] == '1' else 'bitişik'}" for i in range(3) if gaps[i] in "01"]
    if gap_parts:
        parts.append(", ".join(gap_parts))
    if rest and (side := side_text(rest[0], hand)):
        parts.append(side)
    return " · ".join(parts)


def pattern_text(pattern: str | None) -> str:
    if not pattern:
        return "-"
    open_fingers = [FINGER_NAMES[i] for i, b in enumerate(pattern) if b == "1"]
    return f"{len(open_fingers)} parmak açık" + (f" ({', '.join(open_fingers)})" if open_fingers else "")


class HandAnalyzer:
    def __init__(self, models_dir: Path):
        model = Path(models_dir) / GESTURE_MODEL_FILE
        if not model.exists():
            raise FileNotFoundError(f"Model dosyası yok: {model} (python scripts/download_models.py)")
        options = vision.GestureRecognizerOptions(
            base_options=BaseOptions(model_asset_path=str(model)),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=1,
            min_hand_detection_confidence=0.6,
            min_hand_presence_confidence=0.6,
            min_tracking_confidence=0.5,
        )
        self._recognizer = vision.GestureRecognizer.create_from_options(options)
        self._last_ts = 0

    def detect(self, bgr: np.ndarray) -> HandObs | None:
        rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
        ts = int(time.monotonic() * 1000)
        if ts <= self._last_ts:  # VIDEO modu artan zaman damgası ister
            ts = self._last_ts + 1
        self._last_ts = ts
        res = self._recognizer.recognize_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts)
        if not res.hand_landmarks:
            return None
        h, w = bgr.shape[:2]
        pts = np.array([[lm.x * w, lm.y * h] for lm in res.hand_landmarks[0]], np.float32)
        cat = res.handedness[0][0] if res.handedness else None
        top = res.gestures[0][0] if res.gestures and res.gestures[0] else None
        builtin = top.category_name if top and top.category_name in BUILTIN_GESTURES else None
        pattern = finger_pattern(pts)
        return HandObs(
            points=pts,
            handedness=cat.category_name if cat else "?",
            score=float(cat.score) if cat else 0.0,
            features=hand_features(pts),
            pattern=pattern,
            builtin=builtin,
            builtin_score=float(top.score) if builtin else 0.0,
            gaps=finger_gaps(pts, pattern),
            side=palm_side(pts),
        )

    def close(self) -> None:
        self._recognizer.close()


def _palm_angle(features: np.ndarray) -> np.ndarray:
    """(N, 42) öznitelikler için bilek (0) → orta parmak kökü (9) doğrultusunun açısı (radyan)."""
    return np.arctan2(features[:, 19], features[:, 18]).astype(np.float32)


class GestureMatcher:
    """Kayıtlı hareket örnekleri arasında en yakın komşu araması.

    Her hareketin bir şekil imzası vardır (shape_signature; ör. vulkan "01111/010"). Canlı elin şekli
    imzaya uymuyorsa o hareket aday olmaz; böylece kayıtlı olmayan bir el şekli (ör. açık avuç),
    mesafe eşiğinin altında kalsa bile en yakın kayıtlı harekete bağlanmaz. İmzaya uyan
    hareketler arasındaki ince ayrımı mesafe yapar."""

    def __init__(self) -> None:
        self.samples = np.zeros((0, FEATURE_DIM), np.float32)
        self.owner: np.ndarray = np.zeros(0, np.int32)
        self.sample_fits: np.ndarray = np.zeros(0, bool)   # örnek kendi hareketinin imzasına uyuyor mu
        self.sample_angles: np.ndarray = np.zeros(0, np.float32)  # bilek→orta parmak kökü açısı (radyan)
        self.ids: list[str] = []
        self.names: list[str] = []
        self.signatures: list[str] = []

    @classmethod
    def from_gestures(cls, gestures: list[dict]) -> "GestureMatcher":
        m = cls()
        rows, owner, fits = [], [], []
        for g in gestures:
            samples = [s for s in g.get("samples", []) if len(s) == FEATURE_DIM]
            if not samples:
                continue
            shapes = [hand_shape(np.asarray(s, np.float32).reshape(-1, 2)) for s in samples]
            signature = shape_signature(shapes)
            m.ids.append(str(g["_id"]))
            m.names.append(g["name"])
            m.signatures.append(signature)
            rows.extend(samples)
            fits.extend(shape_fits(sh, signature) for sh in shapes)
            owner.extend([len(m.ids) - 1] * len(samples))
        if rows:
            m.samples = np.asarray(rows, np.float32)
            m.owner = np.asarray(owner, np.int32)
            m.sample_fits = np.asarray(fits, bool)
            m.sample_angles = _palm_angle(m.samples)
        return m

    def _distances(self, features: np.ndarray) -> np.ndarray:
        """Her örneğe ortalama nokta başına mesafe (avuç uzunluğu cinsinden).

        Canlı el, her örneğin avuç yönüne en fazla ±MAX_TILT_DEG döndürülerek hizalanır."""
        live = features.reshape(-1, 2)
        delta = (self.sample_angles - _palm_angle(features[None, :])[0] + np.pi) % (2 * np.pi) - np.pi
        delta = np.clip(delta, -np.radians(MAX_TILT_DEG), np.radians(MAX_TILT_DEG))
        c, s = np.cos(delta)[:, None], np.sin(delta)[:, None]
        rotated = np.stack([live[:, 0] * c - live[:, 1] * s, live[:, 0] * s + live[:, 1] * c], axis=2)
        diff = rotated.reshape(len(self.samples), -1) - self.samples
        return np.linalg.norm(diff, axis=1) / np.sqrt(FEATURE_DIM / 2)

    def _best_per_gesture(self, dists: np.ndarray, mask: np.ndarray | None = None) -> np.ndarray:
        best = np.full(len(self.ids), np.inf, np.float32)
        if mask is None:
            np.minimum.at(best, self.owner, dists)
        else:
            np.minimum.at(best, self.owner[mask], dists[mask])
        return best

    def __len__(self) -> int:
        return len(self.ids)

    def match(self, features: np.ndarray, shape: str | None = None) -> GestureMatch | None:
        """En yakın kayıtlı hareket. shape (hand_shape) verilirse yalnızca imzası bu şekle uyan
        hareketlerin, imzaya uyan örnekleri arasında aranır."""
        if not self.ids:
            return None
        dists = self._distances(features)
        if shape is not None:
            eligible = np.array([shape_fits(shape, sig) for sig in self.signatures], bool)
            ok = self.sample_fits & eligible[self.owner]
            best = self._best_per_gesture(dists, ok)
            if np.isfinite(best).any():
                order = np.argsort(best)
                i = int(order[0])
                second = float(best[order[1]]) if len(order) > 1 and np.isfinite(best[order[1]]) else None
                return GestureMatch(self.ids[i], self.names[i], float(best[i]), second, True, self.signatures[i])
            # Bu şekle uyan kayıtlı hareket yok: bilgi için en yakını döndür, eşleşme sayılmaz
            best = self._best_per_gesture(dists)
            i = int(np.argmin(best))
            return GestureMatch(self.ids[i], self.names[i], float(best[i]), None, False, self.signatures[i])
        best = self._best_per_gesture(dists)
        order = np.argsort(best)
        i = int(order[0])
        second = float(best[order[1]]) if len(order) > 1 else None
        return GestureMatch(self.ids[i], self.names[i], float(best[i]), second, True, self.signatures[i])
