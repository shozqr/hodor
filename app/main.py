"""FastAPI uygulaması.

Çalıştırma (venv içinde):  uvicorn app.main:app --host 0.0.0.0 --port 8000
Arayüz: http://localhost:8000      API belgeleri: http://localhost:8000/docs
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from . import __version__
from .camera import Camera
from .config import RuntimeSettings, env
from .db import Database
from .engine import Engine
from .routers import gestures, logs, system, users
from .routers.gestures import seed_builtin_gestures
from .serial_link import SerialLink
from .services import Services
from .settings_store import SettingsStore

logging.basicConfig(level=env.log_level.upper(),
                    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
log = logging.getLogger("app")

STATIC_DIR = Path(__file__).parent / "static"


def _build() -> Services:
    db = Database(env.mongo_uri, env.mongo_db)
    db.wait_ready()
    db.ensure_indexes()
    if (n := seed_builtin_gestures(db)):
        log.info("%d hazır hareket veritabanına eklendi", n)
    store = SettingsStore(db)
    camera = Camera()
    serial = SerialLink()
    engine = Engine(db, camera, serial, store, env.models_dir)
    serial.on_event = engine.handle_mcu_event

    def apply(old: RuntimeSettings | None, new: RuntimeSettings) -> None:
        if old is None or (old.camera_source, old.camera_width, old.camera_height) != \
                (new.camera_source, new.camera_width, new.camera_height):
            camera.configure(new.camera_source, new.camera_width, new.camera_height)
        if old is None or (old.serial_port, old.serial_baud) != (new.serial_port, new.serial_baud):
            serial.configure(new.serial_port, new.serial_baud)

    store.subscribe(apply)
    apply(None, store.current)
    serial.start()
    engine.start()
    return Services(db=db, store=store, camera=camera, serial=serial, engine=engine)


@asynccontextmanager
async def lifespan(app: FastAPI):
    log.info("Hodor v%s başlatılıyor (MongoDB: %s)", __version__, env.mongo_uri)
    svc = await run_in_threadpool(_build)
    app.state.svc = svc
    log.info("Hazır: kamera=%s, seri=%s", svc.store.current.camera_source, svc.store.current.serial_port)
    yield
    log.info("Kapatılıyor...")
    svc.engine.stop()
    svc.camera.stop()
    svc.serial.stop()
    svc.db.close()


app = FastAPI(title="Hodor", version=__version__, lifespan=lifespan,
              description="Yüz + el hareketi doğrulamasıyla STM32 röle kontrolü")
app.include_router(system.router)
app.include_router(users.router)
app.include_router(gestures.router)
app.include_router(logs.router)
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.middleware("http")
async def revalidate_ui(request, call_next):
    """Arayüz dosyaları her açılışta sunucuya sorulsun (ETag aynıysa yine önbellekten gelir);
    yoksa uygulama güncellendikten sonra tarayıcı eski app.js'i kullanmaya devam edebilir."""
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/", include_in_schema=False)
def index():
    return FileResponse(STATIC_DIR / "index.html")
