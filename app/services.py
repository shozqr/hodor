"""Uygulama genelinde paylaşılan servis nesneleri (FastAPI lifespan içinde oluşturulur)."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from typing import Any

from bson import ObjectId
from fastapi import HTTPException, Request

from .camera import Camera
from .db import Database, to_oid
from .engine import Engine
from .serial_link import SerialLink
from .settings_store import SettingsStore


@dataclass
class Services:
    db: Database
    store: SettingsStore
    camera: Camera
    serial: SerialLink
    engine: Engine


def get_svc(request: Request) -> Services:
    return request.app.state.svc


def oid_or_404(value: str, what: str = "Kayıt") -> ObjectId:
    oid = to_oid(value)
    if oid is None:
        raise HTTPException(404, f"{what} bulunamadı")
    return oid


def data_url(jpeg_bytes: bytes | None) -> str | None:
    if not jpeg_bytes:
        return None
    return "data:image/jpeg;base64," + base64.b64encode(bytes(jpeg_bytes)).decode()


def iso(dt: Any) -> str | None:
    return dt.isoformat() if dt is not None else None
