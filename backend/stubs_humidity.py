"""窑内湿度空桩。

湿度探针有独立序列与状态码，禁止借用测温仪空桩的成功/错误口径：
探针未通（未接通或无实时读数）一律 501，供封存戳分册统一判齐套。
"""
from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from backend import auth, db, stubs_thermo

router = APIRouter(prefix="/api/stubs/humidity", tags=["stubs"])
bridge_router = APIRouter(prefix="/api/stubs", tags=["stubs"])

# 湿度探针未通的独立错误码：不得借用测温成功码。
HUMIDITY_NOT_READY = 501
HUMIDITY_NOT_READY_DETAIL = "窑内湿度探针未通，禁止盖封存戳"


class HumidityPatch(BaseModel):
    connected: bool
    rh_pct: float | None = None


def ensure_row(conn) -> None:
    if not db.one(conn, "SELECT id FROM stub_humidity WHERE id=1"):
        conn.execute(
            "INSERT INTO stub_humidity(id, connected, rh_pct, updated_at) VALUES (1,0,NULL,NULL)"
        )


@router.get("")
def get_humidity(_user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        ensure_row(conn)
        conn.commit()
        return db.one(conn, "SELECT * FROM stub_humidity WHERE id=1")
    finally:
        conn.close()


@router.post("")
def patch_humidity(body: HumidityPatch, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        ensure_row(conn)
        conn.execute(
            "UPDATE stub_humidity SET connected=?, rh_pct=?, updated_at=? WHERE id=1",
            (1 if body.connected else 0, body.rh_pct, datetime.now(timezone.utc).isoformat()),
        )
        db.audit(conn, user["username"], "stub.humidity", "stub_humidity", body.model_dump())
        conn.commit()
        return db.one(conn, "SELECT * FROM stub_humidity WHERE id=1")
    finally:
        conn.close()


def is_connected(conn) -> bool:
    ensure_row(conn)
    row = db.one(conn, "SELECT * FROM stub_humidity WHERE id=1")
    return bool(row and row["connected"])


def probe(conn) -> dict:
    """湿度探针序列读数：齐套 = 已接通且有实时读数。

    error_code 只取湿度自己的 501，绝不回落到测温仪的 409/成功码。
    """
    ensure_row(conn)
    row = db.one(conn, "SELECT * FROM stub_humidity WHERE id=1")
    connected = bool(row and row["connected"])
    rh_pct = row["rh_pct"] if row else None
    reading_ok = connected and rh_pct is not None
    return {
        "connected": connected,
        "rh_pct": rh_pct,
        "reading_ok": reading_ok,
        "seal_ready": reading_ok,
        "error_code": None if reading_ok else HUMIDITY_NOT_READY,
        "detail": None if reading_ok else HUMIDITY_NOT_READY_DETAIL,
    }


def require_seal_ready(conn) -> dict:
    """封存戳分册唯一判齐套入口；未通抛 501，禁止借用测温码。"""
    data = probe(conn)
    if not data["seal_ready"]:
        raise HTTPException(status_code=HUMIDITY_NOT_READY, detail=HUMIDITY_NOT_READY_DETAIL)
    return data


@bridge_router.get("/bridge")
def get_bridge(_user=Depends(auth.current_user)):
    """空桩桥只读快照：湿度未通时显式 501，页面据此显示未齐套而非假绿。"""
    conn = db.connect()
    try:
        ensure_row(conn)
        stubs_thermo.ensure_row(conn)
        conn.commit()
        thermo = db.one(conn, "SELECT * FROM stub_thermo WHERE id=1") or {}
        humidity = probe(conn)
        thermo_ok = bool(thermo.get("connected"))
        blocking = []
        if not thermo_ok:
            blocking.append("thermo")
        if not humidity["seal_ready"]:
            blocking.append("humidity")
        return {
            "thermo": {
                "connected": thermo_ok,
                "last_temp_c": thermo.get("last_temp_c"),
                "error_code": None if thermo_ok else 409,
            },
            "humidity": humidity,
            "seal_ready": not blocking,
            "blocking": blocking,
        }
    finally:
        conn.close()
