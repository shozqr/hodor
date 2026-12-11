"""Hareketler (gesture).

Hazır hareketler (MediaPipe'ın 7 hareketi) uygulama ilk açıldığında veritabanına eklenir ve listeden
seçilir; kayıt gerektirmez. Kullanıcı ayrıca kameradan kendi hareketlerini kaydedebilir.
"""
from __future__ import annotations

from collections import Counter
from typing import Any

from bson import Binary
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from ..engine import jpeg, utcnow
from ..db import Database
from ..services import Services, data_url, get_svc, iso, oid_or_404
import numpy as np

from ..vision.gesture import (BUILTIN_GESTURES, hand_shape, pattern_text, recording_warning, shape_signature,
                              signature_text)

router = APIRouter(prefix="/api/gestures", tags=["Hareketler"])

MAX_SAMPLES = 120


class GestureRecord(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    description: str = Field("", max_length=200)
    count: int = Field(20, ge=5, le=60)


class GestureAppend(BaseModel):
    count: int = Field(15, ge=3, le=60)


class GestureUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=40)
    description: str | None = Field(None, max_length=200)


def seed_builtin_gestures(db: Database) -> int:
    """Hazır hareketleri (yoksa) ekler. Kullanıcının yaptığı ad değişiklikleri korunur."""
    added = 0
    for order, (key, (name, emoji, desc)) in enumerate(BUILTIN_GESTURES.items()):
        if db.gestures.count_documents({"builtin_key": key}, limit=1):
            continue
        doc = {"name": name, "type": "builtin", "builtin_key": key, "emoji": emoji,
               "description": desc, "order": order, "samples": [], "sample_count": 0,
               "created_at": utcnow(), "updated_at": utcnow()}
        try:
            db.gestures.insert_one(doc)
        except DuplicateKeyError:  # aynı adda kaydedilmiş bir hareket varsa
            doc.pop("_id", None)
            doc["name"] = f"{name} (hazır)"
            db.gestures.insert_one(doc)
        added += 1
    return added


def _is_builtin(g: dict[str, Any]) -> bool:
    return g.get("type") == "builtin"


def _record(svc: Services, count: int):
    if svc.camera.status.get("state") != "running":
        raise HTTPException(409, "Kamera çalışmıyor")
    hands, preview = svc.engine.capture_gesture(count)
    if len(hands) < max(3, count // 2):
        raise HTTPException(422, f"El yeterince görülemedi ({len(hands)}/{count} örnek). "
                                 "Elinizi kameraya gösterip sabit tutun.")
    samples = [[round(float(v), 5) for v in h.features] for h in hands]
    pattern = Counter(h.pattern for h in hands).most_common(1)[0][0]
    hand = Counter(h.handedness for h in hands).most_common(1)[0][0]
    return samples, pattern, hand, preview


def _summary(g: dict[str, Any], used_by: list[str], signature: str | None = None) -> dict[str, Any]:
    return {
        "id": str(g["_id"]),
        "name": g["name"],
        "type": "builtin" if _is_builtin(g) else "custom",
        "builtin_key": g.get("builtin_key"),
        "emoji": g.get("emoji"),
        "description": g.get("description", ""),
        "sample_count": g.get("sample_count", len(g.get("samples", []))),
        "pattern": g.get("pattern"),
        "pattern_text": pattern_text(g.get("pattern")),
        "signature": (sig := signature or _signature(g)),
        "signature_text": signature_text(sig, g.get("hand")),
        "hand": g.get("hand"),
        "preview": data_url(g.get("preview")),
        "used_by": used_by,
        "created_at": iso(g.get("created_at")),
    }


def _signature(g: dict) -> str | None:
    """Kaydedilmiş hareketin şekil imzası (eşleştiricinin kullandığıyla aynı hesap)."""
    samples = [s for s in g.get("samples", []) if len(s) == 42]
    if not samples:
        return None
    return shape_signature([hand_shape(np.asarray(s, np.float32).reshape(-1, 2)) for s in samples])


def _used_by(svc: Services) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for u in svc.db.users.find({"gesture_id": {"$ne": None}}, {"name": 1, "gesture_id": 1}):
        out.setdefault(str(u["gesture_id"]), []).append(u["name"])
    return out


@router.get("")
def list_gestures(svc: Services = Depends(get_svc)):
    used = _used_by(svc)
    gestures = sorted(svc.db.gestures.find({}, {"samples": 0}),
                      key=lambda g: (not _is_builtin(g), g.get("order", 0), g["name"].casefold()))
    matcher = svc.engine.matcher  # imzalar tanımada kullanılanla aynı olsun (liste örnekleri çekmez)
    sigs = dict(zip(matcher.ids, matcher.signatures))
    return [_summary(g, used.get(str(g["_id"]), []), sigs.get(str(g["_id"]))) for g in gestures]


@router.post("/record", status_code=201)
def record_gesture(body: GestureRecord, svc: Services = Depends(get_svc)):
    """Yeni hareket: kullanıcı elini kameraya gösterip ~2-3 sn sabit tutar."""
    name = body.name.strip()
    if svc.db.gestures.find_one({"name": name}, collation={"locale": "tr", "strength": 2}):
        raise HTTPException(409, f"'{name}' adında bir hareket zaten var")
    samples, pattern, hand, preview = _record(svc, body.count)
    doc = {
        "name": name,
        "type": "custom",
        "description": body.description.strip(),
        "samples": samples,
        "sample_count": len(samples),
        "pattern": pattern,
        "hand": hand,
        "preview": Binary(jpeg(preview, 80)) if preview is not None else None,
        "created_at": utcnow(),
        "updated_at": utcnow(),
    }
    try:
        res = svc.db.gestures.insert_one(doc)
    except DuplicateKeyError:
        raise HTTPException(409, f"'{name}' adında bir hareket zaten var")
    svc.engine.reload()
    doc["_id"] = res.inserted_id
    return {**_summary(doc, []), "warning": recording_warning(samples)}


@router.post("/{gesture_id}/record")
def append_samples(gesture_id: str, body: GestureAppend, svc: Services = Depends(get_svc)):
    """Var olan harekete yeni örnekler ekler (farklı açılardan tanımayı güçlendirir)."""
    oid = oid_or_404(gesture_id, "Hareket")
    g = svc.db.gestures.find_one({"_id": oid}, {"samples": 1, "type": 1})
    if not g:
        raise HTTPException(404, "Hareket bulunamadı")
    if _is_builtin(g):
        raise HTTPException(400, "Hazır hareketler modelde tanımlı; örnek eklenmez")
    samples, _pattern, _hand, _preview = _record(svc, body.count)
    all_samples = (g.get("samples", []) + samples)[-MAX_SAMPLES:]
    svc.db.gestures.update_one({"_id": oid}, {"$set": {"samples": all_samples,
                                                       "sample_count": len(all_samples),
                                                       "updated_at": utcnow()}})
    svc.engine.reload()
    return {"sample_count": len(all_samples), "added": len(samples), "warning": recording_warning(all_samples)}


@router.patch("/{gesture_id}")
def update_gesture(gesture_id: str, body: GestureUpdate, svc: Services = Depends(get_svc)):
    oid = oid_or_404(gesture_id, "Hareket")
    changes = {k: v.strip() for k, v in body.model_dump(exclude_none=True).items()}
    if changes:
        try:
            res = svc.db.gestures.update_one({"_id": oid}, {"$set": {**changes, "updated_at": utcnow()}})
        except DuplicateKeyError:
            raise HTTPException(409, "Bu adda bir hareket zaten var")
        if not res.matched_count:
            raise HTTPException(404, "Hareket bulunamadı")
        svc.engine.reload()
    g = svc.db.gestures.find_one({"_id": oid}, {"samples": 0})
    return _summary(g, _used_by(svc).get(gesture_id, []))


@router.delete("/{gesture_id}", status_code=204)
def delete_gesture(gesture_id: str, svc: Services = Depends(get_svc)):
    oid = oid_or_404(gesture_id, "Hareket")
    g = svc.db.gestures.find_one({"_id": oid}, {"type": 1})
    if not g:
        raise HTTPException(404, "Hareket bulunamadı")
    if _is_builtin(g):
        raise HTTPException(400, "Hazır hareketler silinemez (yalnızca yeniden adlandırılabilir)")
    svc.db.gestures.delete_one({"_id": oid})
    # Bu hareketi kullanan kişilerin ataması kaldırılır
    svc.db.users.update_many({"gesture_id": oid}, {"$set": {"gesture_id": None}})
    svc.engine.reload()
