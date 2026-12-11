"""Tanıma motoru ve erişim kararı.

Her kamera karesinde:
  1. Yüzler bulunur, en büyük 3 yüz için SFace vektörü çıkarılıp kayıtlı kişilerle karşılaştırılır.
  2. El iskeleti çıkarılır; hazır hareket sınıflandırıcısının sonucu ve kaydedilmiş hareketlerle
     karşılaştırma birlikte değerlendirilir (bir karede birden fazla hareket eşleşebilir).
  3. Durum makinesi:
       - Aynı kişi ``face_confirm_frames`` kare üst üste tanınınca "doğrulandı" sayılır.
       - Bu kişiye atanmış hareket ``gesture_hold_ms`` boyunca tutulursa -> ERİŞİM VERİLDİ:
         STM32'ye "OPEN <ms>" gönderilir, MongoDB'ye kayıt düşülür, bekleme süresi başlar.
       - Kişi başka bir hareketi uzun süre tutarsa -> REDDEDİLDİ (STM32'ye "DENY", kayıt).
       - Tanınmayan yüz 2 sn'den uzun görünürse -> kayıt (belirli aralıklarla).
  4. Kutular/iskelet çizilmiş kare JPEG olarak yayınlanır (MJPEG akışı).
"""
from __future__ import annotations

import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import cv2
import numpy as np
from bson import Binary, ObjectId

from .camera import Camera
from .config import RuntimeSettings
from .db import Database
from .serial_link import SerialLink, SerialNotConnected
from .settings_store import SettingsStore
from .vision import draw
from .vision.face import FaceAnalyzer, FaceIndex, FaceObs
from .vision.gesture import GestureHit, GestureMatch, GestureMatcher, HandAnalyzer, HandObs

log = logging.getLogger(__name__)

MAX_FACES_EMBED = 3
UNKNOWN_FACE_MIN_S = 2.0
DENY_REPEAT_S = 8.0
RESULT_SHOW_S = 2.5


@dataclass
class Analysis:
    frame: np.ndarray            # (aynalanmış) ham kare
    frame_id: int
    faces: list[FaceObs]
    hand: HandObs | None
    gesture: GestureMatch | None     # en yakın kaydedilmiş hareket (eşik dışı olabilir)
    hits: list[GestureHit]           # bu karede tanınan hareketler


def jpeg(img: np.ndarray, quality: int = 75) -> bytes:
    ok, buf = cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return buf.tobytes() if ok else b""


def small_jpeg(img: np.ndarray, width: int = 320, quality: int = 70) -> bytes:
    h, w = img.shape[:2]
    if w > width:
        img = cv2.resize(img, (width, int(h * width / w)))
    return jpeg(img, quality)


def _rounded(features: np.ndarray) -> list[float]:
    """Kayda yazılan canlı el noktaları (yanlış tanımaları sonradan kayıtlı örneklerle karşılaştırmak için)."""
    return [round(float(v), 4) for v in features]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Engine:
    def __init__(self, db: Database, camera: Camera, serial: SerialLink,
                 store: SettingsStore, models_dir) -> None:
        self.db, self.camera, self.serial, self.store = db, camera, serial, store
        self.face_model = FaceAnalyzer(models_dir)
        self.hand_model = HandAnalyzer(models_dir)
        self.vision_lock = threading.Lock()   # modeller iş parçacığı güvenli değil

        # Veritabanından yüklenen önbellek
        self.face_index = FaceIndex()
        self.matcher = GestureMatcher()
        self.users: dict[str, dict[str, Any]] = {}
        self.gesture_names: dict[str, str] = {}
        self.gesture_emoji: dict[str, str] = {}
        self.builtin_ids: dict[str, str] = {}     # "Victory" -> gesture _id

        # Yayın
        self._jpeg_lock = threading.Lock()
        self.jpeg: bytes = jpeg(draw.placeholder("Baslatiliyor..."))
        self.jpeg_id = 0
        self._analysis_cond = threading.Condition()
        self.analysis: Analysis | None = None
        self.capture_note: str | None = None   # kayıt sırasında görüntüde gösterilen yazı
        self.status: dict[str, Any] = {"state": "STARTING", "message": "Başlatılıyor"}
        self.last_event: dict[str, Any] | None = None
        self.proc_fps = 0.0

        # Durum makinesi
        self._cand_user: str | None = None
        self._cand_count = 0
        self._last_face_t = 0.0
        self._exp_for: str | None = None          # tutma süresi hangi beklenen hareket için
        self._exp_since: float | None = None      # beklenen hareket ne zamandan beri yapılıyor
        self._exp_last = 0.0
        self._other_since: float | None = None    # başka (yanlış) bir hareket ne zamandan beri
        self._other_last = 0.0
        self._unknown_since: float | None = None
        self._last_unknown_log = 0.0
        self._last_deny: dict[str, float] = {}
        self._cooldown_until = 0.0
        self._result: tuple[str, str, float] | None = None   # (durum, mesaj, bitiş zamanı)
        self._need_release = False   # açılıştan sonra hareket bırakılmadan tekrar açılmasın

        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="action")
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.reload()

    # ================================================================ yaşam döngüsü
    def start(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="engine", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3)
        self._executor.shutdown(wait=False, cancel_futures=True)
        self.hand_model.close()

    def reload(self) -> None:
        """Kişi / hareket değişince veritabanından önbelleği yeniler."""
        users = list(self.db.users.find({}, {"name": 1, "gesture_id": 1, "active": 1,
                                             "faces.embedding": 1}))
        gestures = list(self.db.gestures.find({}, {"name": 1, "samples": 1, "builtin_key": 1, "emoji": 1}))
        active = [u for u in users if u.get("active", True)]
        self.face_index = FaceIndex.from_users(active)
        self.matcher = GestureMatcher.from_gestures(gestures)
        self.gesture_names = {str(g["_id"]): g["name"] for g in gestures}
        self.gesture_emoji = {str(g["_id"]): g["emoji"] for g in gestures if g.get("emoji")}
        self.builtin_ids = {g["builtin_key"]: str(g["_id"]) for g in gestures if g.get("builtin_key")}
        self.users = {str(u["_id"]): {"name": u["name"],
                                      "gesture_id": str(u["gesture_id"]) if u.get("gesture_id") else None,
                                      "active": u.get("active", True)} for u in users}
        log.info("Önbellek: %d kişi (%d yüz örneği), %d hazır + %d kaydedilmiş hareket",
                 len(active), len(self.face_index), len(self.builtin_ids), len(self.matcher))

    # ================================================================ ana döngü
    def _loop(self) -> None:
        last_id = 0
        t0, n = time.monotonic(), 0
        while not self._stop.is_set():
            frame, fid = self.camera.wait_frame(last_id, timeout=1.0)
            if frame is None:
                self._publish_no_camera()
                continue
            last_id = fid
            try:
                self._process(frame, fid)
            except Exception:  # noqa: BLE001 - döngü asla ölmesin
                log.exception("Kare işlenirken hata")
                time.sleep(0.2)
            n += 1
            now = time.monotonic()
            if now - t0 >= 1.0:
                self.proc_fps = round(n / (now - t0), 1)
                t0, n = now, 0

    def _publish_no_camera(self) -> None:
        cam = self.camera.status
        img = draw.placeholder("KAMERA YOK", cam.get("error") or f"Durum: {cam.get('state')}")
        self._set_jpeg(jpeg(img))
        self.status = {**self.base_status(), "state": "NO_CAMERA",
                       "message": "Kamera görüntüsü yok: " + (cam.get("error") or cam.get("state", ""))}

    def _set_jpeg(self, data: bytes) -> None:
        with self._jpeg_lock:
            self.jpeg = data
            self.jpeg_id += 1

    def _process(self, frame: np.ndarray, fid: int) -> None:
        cfg = self.store.current
        if cfg.camera_mirror:
            frame = cv2.flip(frame, 1)

        with self.vision_lock:
            faces = self.face_model.detect(frame)
            for face in faces[:MAX_FACES_EMBED]:
                self.face_model.embed(frame, face)
            hand = self.hand_model.detect(frame)
        if hand is not None and cfg.camera_mirror:
            # Model eli görüntüdeki haline göre etiketler; aynalanmış karede sol el sağ el gibi
            # görünür. Gerçek eli göstermek için etiketi ters çevir.
            hand.handedness = {"Left": "Right", "Right": "Left"}.get(hand.handedness, hand.handedness)

        index = self.face_index
        for face in faces:
            if face.embedding is None:
                continue
            face.candidates = index.match(face.embedding)
            if face.candidates:
                uid, sim = face.candidates[0]
                face.similarity = sim
                if sim >= cfg.face_threshold:
                    face.user_id, face.user_name = uid, index.names.get(uid, "?")

        gesture, hits = None, []
        if hand is not None:
            gid = self.builtin_ids.get(hand.builtin or "")
            if gid and hand.builtin_score >= cfg.gesture_builtin_score:
                hits.append(GestureHit(gid, self.gesture_names.get(gid, hand.builtin), "builtin",
                                       hand.builtin_score))
            gesture = self.matcher.match(hand.features, hand.shape)
            if gesture and gesture.pattern_ok and gesture.distance <= cfg.gesture_threshold:
                hits.append(GestureHit(gesture.gesture_id, gesture.name, "custom", gesture.distance))

        analysis = Analysis(frame, fid, faces, hand, gesture, hits)
        with self._analysis_cond:
            self.analysis = analysis
            self._analysis_cond.notify_all()

        state = self._decide(analysis, cfg)
        self._set_jpeg(jpeg(self._annotate(analysis, state, cfg)))

    # ================================================================ karar
    def _decide(self, a: Analysis, cfg: RuntimeSettings) -> dict[str, Any]:
        now = time.monotonic()
        primary = a.faces[0] if a.faces else None

        # --- yüz doğrulama (aynı kişi N kare üst üste)
        if primary is not None:
            self._last_face_t = now
            if primary.user_id:
                if primary.user_id == self._cand_user:
                    self._cand_count += 1
                else:
                    self._cand_user, self._cand_count = primary.user_id, 1
            else:
                self._cand_user, self._cand_count = None, 0
        elif now - self._last_face_t > 0.5:   # kısa kayıplara tolerans
            self._cand_user, self._cand_count = None, 0
        confirmed = self._cand_user if self._cand_count >= cfg.face_confirm_frames else None

        # --- tanınmayan yüz takibi
        if primary is not None and primary.embedding is not None and not primary.user_id:
            self._unknown_since = self._unknown_since or now
        else:
            self._unknown_since = None

        state, message, progress = "IDLE", "Kameraya bakın", 0.0
        user = self.users.get(confirmed, {}) if confirmed else {}
        expected = user.get("gesture_id")

        # --- hareket tutma süreleri (0.3 sn'lik kısa kayıplara tolerans)
        if expected != self._exp_for:
            self._exp_for, self._exp_since, self._other_since = expected, None, None
        hit_ids = {h.gesture_id for h in a.hits}
        exp_now = expected is not None and expected in hit_ids
        other_now = bool(hit_ids - {expected}) and not exp_now
        if exp_now:
            self._exp_since, self._exp_last = self._exp_since or now, now
        elif self._exp_since is not None and now - self._exp_last > 0.3:
            self._exp_since = None
        if other_now:
            self._other_since, self._other_last = self._other_since or now, now
        elif self._other_since is not None and now - self._other_last > 0.3:
            self._other_since = None
        held_ms = (now - self._exp_since) * 1000 if self._exp_since else 0.0
        other_ms = (now - self._other_since) * 1000 if self._other_since else 0.0

        # Kapı açıldıktan sonra aynı hareket bırakılmadan yeniden açılmasın
        if self._need_release and (self._exp_since is None or confirmed is None):
            self._need_release = False

        if self.capture_note:
            state, message = "CAPTURE", self.capture_note
        elif self._result and now < self._result[2]:
            state, message = self._result[0], self._result[1]
        elif now < self._cooldown_until:
            state = "COOLDOWN"
            message = f"Bekleme: {self._cooldown_until - now:.1f} sn"
        elif confirmed:
            name = user.get("name", "?")
            if not expected or expected not in self.gesture_names:
                state, message = "NO_GESTURE", f"{name}: bu kişiye hareket atanmamış"
            elif self._exp_since is not None and self._need_release:
                state, message = "WAIT_GESTURE", f"{name}: tekrar açmak için elinizi indirip yeniden yapın"
            elif self._exp_since is not None:
                progress = held_ms / max(1, cfg.gesture_hold_ms)
                state, message = "HOLD", f"{name}: hareketi tutun..."
                if held_ms >= cfg.gesture_hold_ms:
                    self._grant(a, confirmed, name, cfg)
                    state, message, progress = "GRANTED", f"Hoş geldin {name}! Kapı açılıyor", 1.0
            elif other_ms >= max(1200, cfg.gesture_hold_ms * 2):
                # Kayıtlı ama bu kişiye ait olmayan bir hareket uzun süre tutuldu
                if now - self._last_deny.get(confirmed, 0) > DENY_REPEAT_S:
                    self._last_deny[confirmed] = now
                    self._deny(a, confirmed, name, cfg)
                state, message = "DENIED", f"{name}: hareket yanlış"
                self._result = ("DENIED", message, now + 1.5)
            elif a.hand is not None and not a.hits:
                state, message = "WAIT_GESTURE", f"{name}: hareket tanınmadı, tekrar deneyin"
            else:
                state, message = "WAIT_GESTURE", f"Merhaba {name}, hareketinizi yapın"
        elif primary is not None and primary.user_id:
            state, message = "VERIFYING", f"Tanınıyor: {primary.user_name}"
        elif self._unknown_since is not None:
            state, message = "UNKNOWN", "Yüz tanınmadı"
            if (now - self._unknown_since >= UNKNOWN_FACE_MIN_S
                    and now - self._last_unknown_log >= cfg.unknown_log_interval_s):
                self._last_unknown_log = now
                self._log_unknown(a)

        face_info = None
        if primary is not None:
            face_info = {"name": primary.user_name, "known": bool(primary.user_id),
                         "score": round(primary.similarity, 3), "count": len(a.faces),
                         "best_match": (self.face_index.names.get(primary.candidates[0][0])
                                        if primary.candidates else None)}
        gesture_info = None
        if a.hand is not None:
            g = a.gesture
            gesture_info = {"matched": [f"{self._label(h.gesture_id, h.name)} {draw.pct(h.similarity)}" for h in a.hits],
                            "nearest": g.name if g else None,
                            "distance": round(g.distance, 3) if g else None,
                            "similarity": round(g.similarity, 3) if g else None,
                            "pattern_ok": g.pattern_ok if g else None,
                            "signature": g.signature if g else None,
                            "builtin": a.hand.builtin, "builtin_score": round(a.hand.builtin_score, 2),
                            "pattern": a.hand.pattern, "shape": a.hand.shape, "hand": a.hand.handedness,
                            "held_ms": int(held_ms)}

        self.status = {
            **self.base_status(),
            "state": state, "message": message, "progress": round(min(1.0, progress), 3),
            "face": face_info, "gesture": gesture_info,
            "confirmed_user": self.users.get(confirmed, {}).get("name") if confirmed else None,
            "expected_gesture": self._label(expected) if expected in self.gesture_names else None,
            "cooldown_ms": max(0, int((self._cooldown_until - now) * 1000)),
        }
        return self.status

    def _label(self, gid: str | None, fallback: str = "?") -> str:
        """Arayüz için emojili hareket adı (ör. "✌️ Zafer işareti")."""
        name = self.gesture_names.get(gid or "", fallback)
        emoji = self.gesture_emoji.get(gid or "")
        return f"{emoji} {name}" if emoji else name

    def base_status(self) -> dict[str, Any]:
        return {
            "proc_fps": self.proc_fps,
            "camera": dict(self.camera.status),
            "serial": dict(self.serial.status),
            "door_open": self.serial.door_open,
            "last_event": self.last_event,
            "counts": {"users": len(self.users), "gestures": len(self.gesture_names)},
        }

    # ================================================================ eylemler
    def _grant(self, a: Analysis, uid: str, name: str, cfg: RuntimeSettings) -> None:
        now = time.monotonic()
        self._cooldown_until = now + max(cfg.door_open_ms, cfg.cooldown_ms) / 1000
        self._result = ("GRANTED", f"Hoş geldin {name}! Kapı açıldı", now + RESULT_SHOW_S)
        self._need_release = True
        primary = a.faces[0]
        expected = self.users.get(uid, {}).get("gesture_id")
        hit = next((h for h in a.hits if h.gesture_id == expected), None)
        snapshot = small_jpeg(self._annotate(a, {"state": "GRANTED", "message": f"ERISIM: {name}"}, cfg))
        fields = dict(user_id=ObjectId(uid), user_name=name,
                      gesture_name=self._label(expected),
                      face_score=round(primary.similarity, 3),
                      gesture_dist=round(hit.score, 3) if hit and hit.kind == "custom" else None,
                      gesture_score=round(hit.score, 2) if hit and hit.kind == "builtin" else None,
                      hand_pattern=a.hand.shape if a.hand else None,
                      hand=a.hand.handedness if a.hand else None,
                      hand_features=_rounded(a.hand.features) if a.hand else None,
                      source="camera", snapshot=snapshot)

        def action() -> None:
            mcu, msg = "ok", "Kapı açıldı"
            try:
                resp = self.serial.open_door(cfg.door_open_ms)
                if not resp.upper().startswith("OK"):
                    mcu, msg = "error", f"STM32 cevabı: {resp}"
            except SerialNotConnected:
                mcu, msg = "offline", "Erişim verildi fakat STM32 bağlı değil (röle tetiklenmedi)"
            except TimeoutError as exc:
                mcu, msg = "timeout", str(exc)
            self.log_event("granted", mcu=mcu, message=msg, **fields)

        self._executor.submit(action)

    def _deny(self, a: Analysis, uid: str, name: str, cfg: RuntimeSettings) -> None:
        user = self.users.get(uid, {})
        expected = self._label(user.get("gesture_id")) if user.get("gesture_id") else None
        snapshot = small_jpeg(self._annotate(a, {"state": "DENIED", "message": f"RED: {name}"}, cfg))
        wrong = [h for h in a.hits if h.gesture_id != user.get("gesture_id")]
        shown = ", ".join(self._label(h.gesture_id, h.name) for h in wrong) or "tanımsız hareket"
        dist = next((h.score for h in wrong if h.kind == "custom"), None)
        score = next((h.score for h in wrong if h.kind == "builtin"), None)

        def action() -> None:
            try:
                self.serial.deny()
            except Exception:  # noqa: BLE001 - kart yoksa sadece kaydet
                pass
            self.log_event("denied", user_id=ObjectId(uid), user_name=name,
                           gesture_name=shown, expected_gesture=expected,
                           face_score=round(a.faces[0].similarity, 3),
                           gesture_dist=round(dist, 3) if dist is not None else None,
                           gesture_score=round(score, 2) if score is not None else None,
                           hand_pattern=a.hand.shape if a.hand else None,
                           hand=a.hand.handedness if a.hand else None,
                           hand_features=_rounded(a.hand.features) if a.hand else None,
                           source="camera", message=f"Yanlış hareket: {shown} (beklenen: {expected})",
                           snapshot=snapshot)

        self._executor.submit(action)

    def _log_unknown(self, a: Analysis) -> None:
        primary = a.faces[0]
        cfg = self.store.current
        snapshot = small_jpeg(self._annotate(a, {"state": "UNKNOWN", "message": "TANINMAYAN YUZ"}, cfg))
        best = self.face_index.names.get(primary.candidates[0][0]) if primary.candidates else None
        self._executor.submit(self.log_event, "unknown_face", face_score=round(primary.similarity, 3),
                              source="camera", snapshot=snapshot,
                              message=f"Tanınmayan yüz (en yakın: {best or '-'})")

    def handle_mcu_event(self, line: str) -> None:
        """STM32'den gelen kendiliğinden olaylar (seri okuma iş parçacığında çağrılır)."""
        up = line.upper()
        if up.startswith("EVT BUTTON"):
            self._executor.submit(self.log_event, "button", source="mcu",
                                  message="İçeriden çıkış butonu (B1) ile kapı açıldı")
        elif up.startswith("EVT BOOT"):
            self._executor.submit(self.log_event, "system", source="mcu",
                                  message=f"STM32 başlatıldı ({line[8:].strip()})")

    def log_event(self, event: str, snapshot: bytes | None = None, **fields: Any) -> str:
        doc = {"ts": utcnow(), "event": event, **{k: v for k, v in fields.items() if v is not None}}
        if snapshot:
            doc["snapshot"] = Binary(snapshot)
        try:
            res = self.db.logs.insert_one(doc)
        except Exception:  # noqa: BLE001
            log.exception("Kayıt yazılamadı")
            return ""
        self.last_event = {"id": str(res.inserted_id), "event": event,
                           "user_name": fields.get("user_name"), "message": fields.get("message"),
                           "ts": doc["ts"].isoformat()}
        log.info("Olay: %s %s %s", event, fields.get("user_name") or "", fields.get("message") or "")
        return str(res.inserted_id)

    # ================================================================ çizim
    def _annotate(self, a: Analysis, status: dict[str, Any], cfg: RuntimeSettings) -> np.ndarray:
        img = a.frame.copy()
        for i, face in enumerate(a.faces):
            draw.draw_face(img, face, primary=(i == 0))
        if a.hand is not None:
            if a.hits:
                label = " / ".join(f"{h.name} {draw.pct(h.similarity)}" for h in a.hits)
                draw.draw_hand(img, a.hand, label, draw.BLUE)
            else:
                g = a.gesture
                near = (f" ~{g.name} {draw.pct(g.similarity)}" + ("" if g.pattern_ok else " sekil farkli")) if g else ""
                draw.draw_hand(img, a.hand, f"? {a.hand.shape}{near}", draw.GREY)
        state = status.get("state", "")
        color = {"GRANTED": draw.GREEN, "DENIED": draw.RED, "UNKNOWN": draw.RED,
                 "HOLD": draw.YELLOW, "WAIT_GESTURE": draw.YELLOW, "NO_GESTURE": draw.YELLOW,
                 "CAPTURE": draw.BLUE, "COOLDOWN": draw.GREEN}.get(state, (200, 200, 200))
        draw.draw_banner(img, status.get("message", ""), color)
        if status.get("progress"):
            draw.draw_progress(img, status["progress"], draw.GREEN)
        return img

    # ================================================================ kayıt (arayüzden)
    def wait_analysis(self, last_id: int, timeout: float = 1.0) -> Analysis | None:
        with self._analysis_cond:
            self._analysis_cond.wait_for(
                lambda: self.analysis is not None and self.analysis.frame_id != last_id, timeout=timeout)
            a = self.analysis
            return a if a is not None and a.frame_id != last_id else None

    def capture_faces(self, count: int, interval: float = 0.35, timeout: float = 12.0) -> list[FaceObs]:
        """Canlı görüntüden ``count`` adet yüz örneği toplar (en büyük yüz)."""
        got: list[FaceObs] = []
        last_id, last_t = -1, 0.0
        deadline = time.monotonic() + timeout
        try:
            while len(got) < count and time.monotonic() < deadline:
                self.capture_note = f"YUZ KAYDI {len(got)}/{count} - kameraya bakin"
                a = self.wait_analysis(last_id)
                if a is None:
                    continue
                last_id = a.frame_id
                if not a.faces or a.faces[0].embedding is None:
                    continue
                if len(a.faces) > 1 and a.faces[1].area > a.faces[0].area * 0.5:
                    self.capture_note = "Kadrajda birden fazla yuz var!"
                    continue
                if time.monotonic() - last_t < interval:
                    continue
                got.append(a.faces[0])
                last_t = time.monotonic()
        finally:
            self.capture_note = None
        return got

    def capture_gesture(self, count: int, interval: float = 0.1,
                        timeout: float = 15.0) -> tuple[list[HandObs], np.ndarray | None]:
        """Canlı görüntüden ``count`` adet el iskeleti örneği toplar."""
        got: list[HandObs] = []
        preview = None
        last_id, last_t = -1, 0.0
        deadline = time.monotonic() + timeout
        try:
            while len(got) < count and time.monotonic() < deadline:
                self.capture_note = f"HAREKET KAYDI {len(got)}/{count} - eli sabit tutun"
                a = self.wait_analysis(last_id)
                if a is None:
                    continue
                last_id = a.frame_id
                if a.hand is None or time.monotonic() - last_t < interval:
                    continue
                got.append(a.hand)
                last_t = time.monotonic()
                if len(got) == max(1, count // 2):
                    preview = draw.hand_preview(a.frame, a.hand)
        finally:
            self.capture_note = None
        if preview is None and got:
            a = self.analysis
            if a is not None and a.hand is not None:
                preview = draw.hand_preview(a.frame, a.hand)
        return got, preview

    def embed_image(self, img: np.ndarray) -> list[FaceObs]:
        """Yüklenen bir fotoğraftaki yüzleri bulur ve vektörlerini çıkarır."""
        with self.vision_lock:
            faces = self.face_model.detect(img, min_size=30)
            for f in faces[:1]:
                self.face_model.embed(img, f)
        return faces

    def identify(self, emb: np.ndarray, exclude: str | None = None) -> tuple[str, float] | None:
        for uid, sim in self.face_index.match(emb):
            if uid != exclude:
                return uid, sim
        return None
