"""MongoDB (NoSQL) bağlantısı.

Koleksiyonlar
-------------
users        : {name, active, gesture_id, faces: [{embedding[128], image(jpeg), source, created_at}], ...}
gestures     : {name, type: builtin|custom, builtin_key, emoji, samples: [[42 sayı], ...], pattern, preview(jpeg), ...}
access_logs  : {ts, event, user_id, user_name, gesture_name, face_score, gesture_dist, source, message, snapshot}
settings     : {_id: "runtime", <arayüzden değiştirilen ayarlar>}
"""
from __future__ import annotations

import logging
import time

from bson import ObjectId
from bson.errors import InvalidId
from pymongo import DESCENDING, MongoClient
from pymongo.collation import Collation
from pymongo.errors import PyMongoError

log = logging.getLogger(__name__)

# Türkçe, büyük/küçük harf duyarsız karşılaştırma ("Ahmet" == "ahmet")
TR_CI = Collation(locale="tr", strength=2)


class Database:
    def __init__(self, uri: str, name: str):
        self.client: MongoClient = MongoClient(uri, serverSelectionTimeoutMS=3000, tz_aware=True)
        self.db = self.client[name]
        self.users = self.db["users"]
        self.gestures = self.db["gestures"]
        self.logs = self.db["access_logs"]
        self.settings = self.db["settings"]

    def wait_ready(self, timeout_s: float = 60.0) -> None:
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                self.client.admin.command("ping")
                log.info("MongoDB bağlantısı hazır")
                return
            except PyMongoError as exc:
                if time.monotonic() > deadline:
                    raise RuntimeError(f"MongoDB'ye bağlanılamadı: {exc}") from exc
                log.warning("MongoDB bekleniyor... (%s)", exc.__class__.__name__)
                time.sleep(2)

    def ensure_indexes(self) -> None:
        self.users.create_index("name", unique=True, collation=TR_CI, name="uniq_name")
        self.gestures.create_index("name", unique=True, collation=TR_CI, name="uniq_name")
        self.gestures.create_index("builtin_key", unique=True, name="uniq_builtin",
                                   partialFilterExpression={"builtin_key": {"$exists": True}})
        self.logs.create_index([("ts", DESCENDING)], name="ts_desc")
        self.logs.create_index([("event", 1), ("ts", DESCENDING)], name="event_ts")

    def ping(self) -> bool:
        try:
            self.client.admin.command("ping")
            return True
        except PyMongoError:
            return False

    def close(self) -> None:
        self.client.close()


def to_oid(value: str) -> ObjectId | None:
    try:
        return ObjectId(value)
    except (InvalidId, TypeError):
        return None
