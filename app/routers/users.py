"""Kişiler: ekle / listele / güncelle / sil, kameradan veya dosyadan yüz örneği ekle."""
from __future__ import annotations

from typing import Any

import cv2
import numpy as np
from bson import Binary
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from pymongo.errors import DuplicateKeyError

from ..engine import jpeg, utcnow
from ..services import Services, data_url, get_svc, iso, oid_or_404
from ..vision.face import FaceObs

router = APIRouter(prefix="/api/users", tags=["Kişiler"])

MAX_FACES_PER_USER = 30


class UserCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    gesture_id: str | None = None


class UserUpdate(BaseModel):
    name: str | None = Field(None, min_length=1, max_length=60)
    gesture_id: str | None = None
    active: bool | None = None
    clear_gesture: bool = False


class CaptureRequest(BaseModel):
    count: int = Field(5, ge=1, le=15)


def _gesture_oid(svc: Services, gesture_id: str | None):
    if not gesture_id:
        return None
    oid = oid_or_404(gesture_id, "Hareket")
    if not svc.db.gestures.count_documents({"_id": oid}, limit=1):
        raise HTTPException(404, "Hareket bulunamadı")
    return oid


def _summary(u: dict[str, Any], gesture_names: dict[str, str],
             gesture_emoji: dict[str, str] | None = None) -> dict[str, Any]:
    gesture_emoji = gesture_emoji or {}
    faces = u.get("faces", [])
    gid = str(u["gesture_id"]) if u.get("gesture_id") else None
    return {
        "id": str(u["_id"]),
        "name": u["name"],
        "active": u.get("active", True),
        "gesture_id": gid,
        "gesture_name": gesture_names.get(gid) if gid else None,
        "gesture_emoji": gesture_emoji.get(gid) if gid else None,
        "face_count": len(faces),
        "thumb": data_url(faces[0].get("image")) if faces else None,
        "created_at": iso(u.get("created_at")),
    }


def _get_user(svc: Services, user_id: str) -> dict[str, Any]:
    u = svc.db.users.find_one({"_id": oid_or_404(user_id, "Kişi")})
    if not u:
        raise HTTPException(404, "Kişi bulunamadı")
    return u


def _store_faces(svc: Services, user: dict[str, Any], faces: list[FaceObs], source: str) -> dict[str, Any]:
    uid = str(user["_id"])
    existing = len(user.get("faces", []))
    if existing + len(faces) > MAX_FACES_PER_USER:
        faces = faces[:max(0, MAX_FACES_PER_USER - existing)]
        if not faces:
            raise HTTPException(400, f"Bir kişi için en fazla {MAX_FACES_PER_USER} yüz örneği saklanır")

    # Bu yüz başka bir kayıtlı kişiye çok mu benziyor? (yanlış kişiye ekleme uyarısı)
    warning = None
    threshold = svc.store.current.face_threshold
    for f in faces:
        other = svc.engine.identify(f.embedding, exclude=uid)
        if other and other[1] >= threshold:
            warning = (f"Dikkat: bu yüz '{svc.engine.face_index.names.get(other[0], '?')}' "
                       f"kişisine de benziyor (benzerlik %{round(other[1] * 100)})")
            break

    docs = [{
        "embedding": [round(float(v), 6) for v in f.embedding],
        "image": Binary(jpeg(f.aligned, 85)),
        "det_score": round(f.det_score, 3),
        "source": source,
        "created_at": utcnow(),
    } for f in faces]
    svc.db.users.update_one({"_id": user["_id"]},
                            {"$push": {"faces": {"$each": docs}}, "$set": {"updated_at": utcnow()}})
    svc.engine.reload()
    return {"added": len(docs), "face_count": existing + len(docs), "warning": warning}


@router.get("")
def list_users(svc: Services = Depends(get_svc)):
    users = svc.db.users.find({}, {"faces.embedding": 0}).sort("name", 1)
    return [_summary(u, svc.engine.gesture_names, svc.engine.gesture_emoji) for u in users]


@router.post("", status_code=201)
def create_user(body: UserCreate, svc: Services = Depends(get_svc)):
    doc = {
        "name": body.name.strip(),
        "active": True,
        "gesture_id": _gesture_oid(svc, body.gesture_id),
        "faces": [],
        "created_at": utcnow(),
        "updated_at": utcnow(),
    }
    try:
        res = svc.db.users.insert_one(doc)
    except DuplicateKeyError:
        raise HTTPException(409, f"'{doc['name']}' adında bir kişi zaten var")
    svc.engine.reload()
    doc["_id"] = res.inserted_id
    return _summary(doc, svc.engine.gesture_names, svc.engine.gesture_emoji)


@router.get("/{user_id}")
def get_user(user_id: str, svc: Services = Depends(get_svc)):
    u = _get_user(svc, user_id)
    out = _summary(u, svc.engine.gesture_names, svc.engine.gesture_emoji)
    out["faces"] = [{"index": i, "image": data_url(f.get("image")), "source": f.get("source"),
                     "created_at": iso(f.get("created_at"))} for i, f in enumerate(u.get("faces", []))]
    return out


@router.patch("/{user_id}")
def update_user(user_id: str, body: UserUpdate, svc: Services = Depends(get_svc)):
    u = _get_user(svc, user_id)
    changes: dict[str, Any] = {}
    if body.name is not None:
        changes["name"] = body.name.strip()
    if body.active is not None:
        changes["active"] = body.active
    if body.clear_gesture:
        changes["gesture_id"] = None
    elif body.gesture_id:
        changes["gesture_id"] = _gesture_oid(svc, body.gesture_id)
    if changes:
        changes["updated_at"] = utcnow()
        try:
            svc.db.users.update_one({"_id": u["_id"]}, {"$set": changes})
        except DuplicateKeyError:
            raise HTTPException(409, f"'{changes['name']}' adında bir kişi zaten var")
        svc.engine.reload()
    return get_user(user_id, svc)


@router.delete("/{user_id}", status_code=204)
def delete_user(user_id: str, svc: Services = Depends(get_svc)):
    res = svc.db.users.delete_one({"_id": oid_or_404(user_id, "Kişi")})
    if not res.deleted_count:
        raise HTTPException(404, "Kişi bulunamadı")
    svc.engine.reload()


@router.post("/{user_id}/faces/capture")
def capture_faces(user_id: str, body: CaptureRequest, svc: Services = Depends(get_svc)):
    """Kameradan yüz örnekleri çeker (kişi kameraya bakmalı, ~2-3 sn sürer)."""
    u = _get_user(svc, user_id)
    if svc.camera.status.get("state") != "running":
        raise HTTPException(409, "Kamera çalışmıyor")
    faces = svc.engine.capture_faces(body.count)
    if not faces:
        raise HTTPException(422, "Yüz bulunamadı. Kameraya yaklaşın ve aydınlık bir ortamda tekrar deneyin.")
    return _store_faces(svc, u, faces, "camera")


@router.post("/{user_id}/faces/upload")
async def upload_face(user_id: str, file: UploadFile = File(...), svc: Services = Depends(get_svc)):
    u = _get_user(svc, user_id)
    data = await file.read()
    if len(data) > 10 * 1024 * 1024:
        raise HTTPException(413, "Dosya 10 MB'tan büyük")
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise HTTPException(400, "Resim okunamadı (JPEG/PNG yükleyin)")
    if max(img.shape[:2]) > 1280:  # çok büyük fotoğrafları küçült
        s = 1280 / max(img.shape[:2])
        img = cv2.resize(img, (int(img.shape[1] * s), int(img.shape[0] * s)))
    faces = svc.engine.embed_image(img)
    if not faces:
        raise HTTPException(422, "Fotoğrafta yüz bulunamadı")
    return _store_faces(svc, u, faces[:1], "upload")


@router.delete("/{user_id}/faces/{index}")
def delete_face(user_id: str, index: int, svc: Services = Depends(get_svc)):
    u = _get_user(svc, user_id)
    faces = u.get("faces", [])
    if not 0 <= index < len(faces):
        raise HTTPException(404, "Yüz örneği bulunamadı")
    faces.pop(index)
    svc.db.users.update_one({"_id": u["_id"]}, {"$set": {"faces": faces, "updated_at": utcnow()}})
    svc.engine.reload()
    return {"face_count": len(faces)}
