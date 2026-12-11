"""Ayarlar.

İki katman vardır:
1. ``EnvSettings``  : .env dosyası / ortam değişkenlerinden okunan başlangıç değerleri.
2. ``RuntimeSettings``: Arayüzden canlı olarak değiştirilebilen ayarlar. Varsayılanları
   .env'den gelir; arayüzden yapılan değişiklikler MongoDB'de (settings koleksiyonu)
   saklanır ve .env'deki değeri ezer. Arayüzdeki ".env'e dön" butonu bu kaydı siler.
"""
from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class RuntimeSettings(BaseModel):
    """Arayüzden değiştirilebilen ayarlar (alan adları .env anahtarlarıyla aynıdır)."""

    # Kamera: "auto" | "/dev/video0" | "0" | "http://telefon:8080/video" | "ornek.mp4"
    camera_source: str = "auto"
    camera_width: int = Field(640, ge=160, le=1920)
    camera_height: int = Field(480, ge=120, le=1080)
    camera_mirror: bool = True

    # Seri port: "auto" (ST-LINK'i bul) | "/dev/ttyACM0" | "sim" (kartsız deneme) | "none"
    serial_port: str = "auto"
    serial_baud: int = Field(115200, ge=1200, le=2_000_000)

    # Tanıma eşikleri
    face_threshold: float = Field(0.40, ge=0.1, le=0.95)       # SFace kosinüs benzerliği (büyük = daha benzer)
    gesture_threshold: float = Field(0.32, ge=0.05, le=1.5)    # el iskeleti mesafesi (küçük = daha benzer)
    gesture_builtin_score: float = Field(0.55, ge=0.3, le=0.99)  # hazır hareket güven eşiği
    face_confirm_frames: int = Field(3, ge=1, le=30)           # yüz kaç kare üst üste tanınmalı
    gesture_hold_ms: int = Field(700, ge=0, le=5000)           # doğru hareket ne kadar tutulmalı

    # Kapı
    door_open_ms: int = Field(3000, ge=100, le=30000)          # röle ne kadar çekili kalsın
    cooldown_ms: int = Field(4000, ge=0, le=60000)             # açılıştan sonra bekleme
    unknown_log_interval_s: int = Field(30, ge=1, le=3600)     # tanınmayan yüz kaydı sıklığı


class EnvSettings(RuntimeSettings, BaseSettings):
    """.env + ortam değişkenleri. Docker'da docker-compose.yml bunları geçirir."""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env", env_file_encoding="utf-8", extra="ignore"
    )

    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "hodor"
    models_dir: Path = BASE_DIR / "models"
    log_level: str = "INFO"
    timezone: str = "Europe/Istanbul"   # istatistiklerde günlere bölme için


RUNTIME_FIELDS: tuple[str, ...] = tuple(RuntimeSettings.model_fields)

env = EnvSettings()


def env_runtime_defaults() -> RuntimeSettings:
    return RuntimeSettings(**{k: getattr(env, k) for k in RUNTIME_FIELDS})
