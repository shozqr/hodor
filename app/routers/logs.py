"""Erişim kayıtları ve MongoDB aggregation ile istatistikler."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response

from ..config import env
from ..engine import utcnow
from ..services import Services, get_svc, iso, oid_or_404

router = APIRouter(prefix="/api/logs", tags=["Kayıtlar"])

EVENTS = {
    "granted": "Erişim verildi",
    "denied": "Reddedildi (yanlış hareket)",
    "unknown_face": "Tanınmayan yüz",
    "manual": "Arayüzden açıldı",
    "button": "Çıkış butonu (STM32)",
    "system": "Sistem",
}


def _out(d: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(d["_id"]),
        "ts": iso(d.get("ts")),
        "event": d.get("event"),
        "event_text": EVENTS.get(d.get("event", ""), d.get("event")),
        "user_name": d.get("user_name"),
        "gesture_name": d.get("gesture_name"),
        "expected_gesture": d.get("expected_gesture"),
        "face_score": d.get("face_score"),
        "gesture_dist": d.get("gesture_dist"),
        "gesture_score": d.get("gesture_score"),
        "hand_pattern": d.get("hand_pattern"),
        "source": d.get("source"),
        "mcu": d.get("mcu"),
        "message": d.get("message"),
        "has_snapshot": bool(d.get("has_snapshot")),
    }


@router.get("")
def list_logs(limit: int = Query(50, ge=1, le=500), skip: int = Query(0, ge=0),
              event: str | None = None, user: str | None = None,
              svc: Services = Depends(get_svc)):
    query: dict[str, Any] = {}
    if event:
        query["event"] = event
    if user:
        query["user_name"] = user
    # Fotoğrafın ikili verisini listede taşımamak için yalnızca var/yok bilgisini döndür
    cursor = svc.db.logs.aggregate([
        {"$match": query},
        {"$sort": {"ts": -1}},
        {"$skip": skip},
        {"$limit": limit},
        {"$addFields": {"has_snapshot": {"$gt": ["$snapshot", None]}}},
        {"$project": {"snapshot": 0}},
    ])
    total = svc.db.logs.count_documents(query)
    return {"total": total, "items": [_out(d) for d in cursor], "events": EVENTS}


@router.get("/stats")
def stats(days: int = Query(7, ge=1, le=365), svc: Services = Depends(get_svc)):
    since = utcnow() - timedelta(days=days)
    tz = env.timezone
    result = list(svc.db.logs.aggregate([
        {"$match": {"ts": {"$gte": since}}},
        {"$facet": {
            "by_event": [{"$group": {"_id": "$event", "count": {"$sum": 1}}}],
            "by_day": [
                {"$group": {"_id": {"day": {"$dateToString": {"format": "%Y-%m-%d", "date": "$ts",
                                                              "timezone": tz}},
                                    "event": "$event"},
                            "count": {"$sum": 1}}},
                {"$sort": {"_id.day": 1}},
            ],
            "top_users": [
                {"$match": {"event": "granted"}},
                {"$group": {"_id": "$user_name", "count": {"$sum": 1}, "last": {"$max": "$ts"}}},
                {"$sort": {"count": -1}},
                {"$limit": 5},
            ],
        }},
    ]))
    facet = result[0] if result else {"by_event": [], "by_day": [], "top_users": []}
    days_map: dict[str, dict[str, int]] = {}
    for row in facet["by_day"]:
        days_map.setdefault(row["_id"]["day"], {})[row["_id"]["event"]] = row["count"]
    return {
        "days": days,
        "by_event": {r["_id"]: r["count"] for r in facet["by_event"]},
        "by_day": [{"day": d, **c} for d, c in sorted(days_map.items())],
        "top_users": [{"name": r["_id"], "count": r["count"], "last": iso(r["last"])}
                      for r in facet["top_users"]],
    }


@router.get("/{log_id}/snapshot")
def snapshot(log_id: str, svc: Services = Depends(get_svc)):
    d = svc.db.logs.find_one({"_id": oid_or_404(log_id)}, {"snapshot": 1})
    if not d or not d.get("snapshot"):
        raise HTTPException(404, "Görüntü yok")
    return Response(bytes(d["snapshot"]), media_type="image/jpeg",
                    headers={"Cache-Control": "max-age=86400"})


@router.delete("")
def clear_logs(svc: Services = Depends(get_svc)):
    res = svc.db.logs.delete_many({})
    return {"deleted": res.deleted_count}
