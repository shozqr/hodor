"""Çalışma zamanı ayarları: .env varsayılanları + MongoDB'de saklanan arayüz değişiklikleri."""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from pydantic import ValidationError

from .config import RUNTIME_FIELDS, RuntimeSettings, env_runtime_defaults
from .db import Database

log = logging.getLogger(__name__)

DOC_ID = "runtime"
Listener = Callable[[RuntimeSettings, RuntimeSettings], None]


class SettingsStore:
    def __init__(self, db: Database):
        self._db = db
        self._lock = threading.Lock()
        self._listeners: list[Listener] = []
        self.defaults = env_runtime_defaults()
        doc = db.settings.find_one({"_id": DOC_ID}) or {}
        self._overrides = {k: v for k, v in doc.items() if k in RUNTIME_FIELDS}
        try:
            self.current = self._merge(self._overrides)
        except ValidationError as exc:
            log.warning("Kayıtlı ayarlar geçersiz, .env varsayılanları kullanılıyor: %s", exc)
            self._overrides = {}
            self.current = self.defaults

    def _merge(self, overrides: dict[str, Any]) -> RuntimeSettings:
        return RuntimeSettings(**{**self.defaults.model_dump(), **overrides})

    def subscribe(self, listener: Listener) -> None:
        self._listeners.append(listener)

    def _notify(self, old: RuntimeSettings, new: RuntimeSettings) -> None:
        for fn in self._listeners:
            try:
                fn(old, new)
            except Exception:  # bir dinleyicinin hatası diğerlerini durdurmasın
                log.exception("Ayar dinleyicisi hata verdi")

    def update(self, changes: dict[str, Any]) -> RuntimeSettings:
        changes = {k: v for k, v in changes.items() if k in RUNTIME_FIELDS}
        with self._lock:
            overrides = {**self._overrides, **changes}
            new = self._merge(overrides)  # geçersizse ValidationError fırlatır
            # .env ile aynı olan değerleri ayrıca saklamaya gerek yok
            overrides = {k: v for k, v in new.model_dump().items()
                         if k in overrides and v != getattr(self.defaults, k)}
            self._db.settings.replace_one({"_id": DOC_ID}, {"_id": DOC_ID, **overrides}, upsert=True)
            old, self.current, self._overrides = self.current, new, overrides
        self._notify(old, new)
        return new

    def reset(self) -> RuntimeSettings:
        with self._lock:
            self._db.settings.delete_one({"_id": DOC_ID})
            old, self.current, self._overrides = self.current, self.defaults, {}
        self._notify(old, self.current)
        return self.current

    def describe(self) -> dict[str, Any]:
        return {
            "values": self.current.model_dump(),
            "env_defaults": self.defaults.model_dump(),
            "overridden": sorted(self._overrides),
        }
