"""Durum, canlı görüntü akışı, cihaz listesi, ayarlar, kapı ve seri port komutları."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel, Field, ValidationError

from .. import __version__, devices
from ..serial_link import SerialNotConnected
from ..services import Services, get_svc

router = APIRouter(prefix="/api", tags=["Sistem"])


# ------------------------------------------------------------------ durum & görüntü
@router.get("/health")
def health(svc: Services = Depends(get_svc)):
    return {"ok": True, "version": __version__, "mongo": svc.db.ping(),
            "camera": svc.camera.status.get("state"), "serial": svc.serial.status.get("state")}


@router.get("/status")
def status(svc: Services = Depends(get_svc)):
    return {**svc.engine.base_status(), **svc.engine.status, "mongo": svc.db.ping()}


@router.get("/stream")
async def stream(request: Request, svc: Services = Depends(get_svc)):
    """MJPEG canlı görüntü: <img src="/api/stream"> ile gösterilir."""
    engine = svc.engine

    async def frames():
        last = -1
        while not await request.is_disconnected():
            if engine.jpeg_id != last:
                last, data = engine.jpeg_id, engine.jpeg
                yield (b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                       + str(len(data)).encode() + b"\r\n\r\n" + data + b"\r\n")
            await asyncio.sleep(0.03)

    return StreamingResponse(frames(), media_type="multipart/x-mixed-replace; boundary=frame",
                             headers={"Cache-Control": "no-store"})


@router.get("/snapshot.jpg")
def snapshot(svc: Services = Depends(get_svc)):
    return Response(svc.engine.jpeg, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


# ------------------------------------------------------------------ cihazlar & ayarlar
@router.get("/devices")
def list_devices():
    return {"cameras": devices.list_cameras(), "serial_ports": devices.list_serial_ports()}


@router.get("/settings")
def get_settings(svc: Services = Depends(get_svc)):
    return svc.store.describe()


@router.put("/settings")
def put_settings(body: dict, svc: Services = Depends(get_svc)):
    try:
        svc.store.update(body)
    except ValidationError as exc:
        errors = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise HTTPException(422, f"Geçersiz ayar: {errors}")
    return svc.store.describe()


@router.delete("/settings")
def reset_settings(svc: Services = Depends(get_svc)):
    svc.store.reset()
    return svc.store.describe()


# ------------------------------------------------------------------ kapı & seri port
class DoorOpen(BaseModel):
    ms: int | None = Field(None, ge=100, le=30000)


class SerialCommand(BaseModel):
    line: str = Field(min_length=1, max_length=60)


def _serial_call(fn, *args):
    try:
        return fn(*args)
    except SerialNotConnected as exc:
        raise HTTPException(503, str(exc))
    except TimeoutError as exc:
        raise HTTPException(504, str(exc))


@router.post("/door/open")
def door_open(body: DoorOpen, svc: Services = Depends(get_svc)):
    ms = body.ms or svc.store.current.door_open_ms
    resp = _serial_call(svc.serial.open_door, ms)
    svc.engine.log_event("manual", source="web", mcu="ok" if resp.upper().startswith("OK") else "error",
                         message=f"Arayüzden {ms} ms açıldı")
    return {"response": resp}


@router.post("/door/close")
def door_close(svc: Services = Depends(get_svc)):
    return {"response": _serial_call(svc.serial.close_door)}


@router.post("/serial/command")
def serial_command(body: SerialCommand, svc: Services = Depends(get_svc)):
    return {"response": _serial_call(svc.serial.command, body.line)}


@router.get("/serial/traffic")
def serial_traffic(after: int = 0, svc: Services = Depends(get_svc)):
    return {"items": svc.serial.traffic_since(after), "status": svc.serial.status}
