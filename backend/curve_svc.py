"""测温曲线采集与封存。

本仓选定乙路落库：湿度探针未通时封存口只写影子封存意图，正式封存戳零新增；
湿度齐套后由影子意图原子升正。甲路失败面同样被堵死（正式位零新增），
两口径禁混用：正式戳只能经本服务升正，不得由旁路键借用测温成功码写入。
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from backend import auth, db
from backend import locks_svc, stubs_thermo
from backend import rules, stubs_humidity

router = APIRouter(prefix="/api/curves", tags=["curves"])

# 封存戳分册唯一互斥键；旁路键不得代持。
SEAL_LOCK_KEY = "湿度封存互斥"


class PointIn(BaseModel):
    minute_offset: int = Field(ge=0, le=72 * 60)
    temp_c: float = Field(gt=0, lt=1600)
    use_stub: bool = False


class SealIn(BaseModel):
    lock_key: str = SEAL_LOCK_KEY


class ShadowEditIn(BaseModel):
    minute_offset: int
    temp_c: float


def _curve_snapshot(conn, firing_id: int) -> tuple[list[dict], float, str]:
    points = db.rows(
        conn,
        "SELECT * FROM curve_points WHERE firing_id=? ORDER BY minute_offset",
        (firing_id,),
    )
    try:
        rules.assert_enough_points(points, 3)
        rules.assert_points_monotonic_time(points)
    except rules.RuleError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    peak = max(p["temp_c"] for p in points)
    blob = json.dumps([(p["minute_offset"], p["temp_c"]) for p in points], ensure_ascii=False)
    token = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:24]
    return points, peak, token


@router.get("/{firing_id}")
def get_curve(firing_id: int, _user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        firing = db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
        if not firing:
            raise HTTPException(status_code=404, detail="窑次不存在")
        points = db.rows(
            conn,
            "SELECT * FROM curve_points WHERE firing_id=? ORDER BY minute_offset",
            (firing_id,),
        )
        seal = db.one(conn, "SELECT * FROM curve_seals WHERE firing_id=?", (firing_id,))
        shadows = db.rows(
            conn,
            "SELECT * FROM shadow_curve_edits WHERE firing_id=? ORDER BY id DESC",
            (firing_id,),
        )
        shadow_seals = db.rows(
            conn,
            "SELECT * FROM shadow_curve_seals WHERE firing_id=? ORDER BY id DESC",
            (firing_id,),
        )
        return {
            "firing": firing,
            "points": points,
            "seal": seal,
            "shadow_edits": shadows,
            "shadow_seals": shadow_seals,
        }
    finally:
        conn.close()


@router.post("/{firing_id}/points")
def add_point(firing_id: int, body: PointIn, user=Depends(auth.current_user)):
    conn = db.connect()
    try:
        firing = db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
        if not firing:
            raise HTTPException(status_code=404, detail="窑次不存在")
        if firing["sealed"]:
            raise HTTPException(status_code=409, detail="曲线已封存，正式点禁止改写")
        temp = body.temp_c
        source = "manual"
        if body.use_stub:
            # 测温点只能借测温仪空桩；不得借湿度探针序列。
            if not stubs_thermo.is_connected(conn):
                raise HTTPException(status_code=409, detail="测温仪空桩未接通，禁止用缓存顶替")
            thermo = db.one(conn, "SELECT * FROM stub_thermo WHERE id=1")
            if thermo and thermo["last_temp_c"] is not None:
                temp = float(thermo["last_temp_c"])
                source = "thermo_stub"
        conn.execute(
            """
            INSERT INTO curve_points(firing_id, minute_offset, temp_c, source)
            VALUES (?,?,?,?)
            ON CONFLICT(firing_id, minute_offset) DO UPDATE SET temp_c=excluded.temp_c, source=excluded.source
            """,
            (firing_id, body.minute_offset, temp, source),
        )
        db.audit(
            conn,
            user["username"],
            "curve.point",
            f"firing:{firing_id}",
            {"minute": body.minute_offset, "temp": temp, "source": source},
        )
        conn.commit()
        return {"ok": True, "temp_c": temp, "source": source}
    finally:
        conn.close()


def _write_shadow_seal(conn, firing_id: int, token: str, peak: float, count: int, reason: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    payload = json.dumps(
        {"seal_token": token, "peak_c": peak, "point_count": count},
        ensure_ascii=False,
    )
    conn.execute(
        """
        INSERT INTO shadow_curve_seals(firing_id, payload, reason, created_at, status)
        VALUES (?,?,?,?, 'pending')
        ON CONFLICT(firing_id) DO UPDATE SET payload=excluded.payload,
          reason=excluded.reason, created_at=excluded.created_at, status='pending'
        """,
        (firing_id, payload, reason, now),
    )


@router.post("/{firing_id}/seal")
def seal_curve(firing_id: int, body: SealIn, user=Depends(auth.current_user)):
    """乙路封存口：互斥键 + 湿度探针判齐套。

    未通则同一事务只落影子封存意图并返回 501；齐套才写正式封存戳。
    """
    if body.lock_key != SEAL_LOCK_KEY:
        raise HTTPException(status_code=409, detail="封存戳分册禁止借用旁路锁键")
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        firing = db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
        if not firing:
            conn.rollback()
            raise HTTPException(status_code=404, detail="窑次不存在")
        if firing["sealed"]:
            conn.rollback()
            raise HTTPException(status_code=409, detail="已封存")
        try:
            locks_svc.require_holder(conn, SEAL_LOCK_KEY, user["username"])
        except HTTPException:
            conn.rollback()
            raise
        try:
            points, peak, token = _curve_snapshot(conn, firing_id)
        except HTTPException:
            conn.rollback()
            raise

        probe = stubs_humidity.probe(conn)
        if not probe["seal_ready"]:
            # 湿度未通：只留影子封存意图，正式封存位禁写。
            _write_shadow_seal(conn, firing_id, token, peak, len(points), probe["detail"])
            db.audit(
                conn,
                user["username"],
                "curve.seal.shadow",
                f"firing:{firing_id}",
                {"token": token, "peak": peak, "reason": probe["detail"]},
            )
            conn.commit()
            raise HTTPException(status_code=stubs_humidity.HUMIDITY_NOT_READY, detail=probe["detail"])

        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO curve_seals(firing_id, seal_token, point_count, peak_c, sealed_by, sealed_at)
            VALUES (?,?,?,?,?,?)
            """,
            (firing_id, token, len(points), peak, user["username"], now),
        )
        conn.execute(
            "UPDATE firings SET sealed=1, sealed_at=?, state='sealed' WHERE id=?",
            (now, firing_id),
        )
        db.audit(conn, user["username"], "curve.seal", f"firing:{firing_id}", {"token": token, "peak": peak})
        conn.commit()
        return db.one(conn, "SELECT * FROM curve_seals WHERE firing_id=?", (firing_id,))
    finally:
        conn.close()


@router.post("/{firing_id}/shadow-seal/promote")
def promote_shadow_seal(firing_id: int, user=Depends(auth.current_user)):
    """乙路升正：齐套后影子意图原子迁入正式封存戳，清影子行。"""
    conn = db.connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        firing = db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
        if not firing:
            conn.rollback()
            raise HTTPException(status_code=404, detail="窑次不存在")
        if firing["sealed"]:
            conn.rollback()
            raise HTTPException(status_code=409, detail="已封存")
        try:
            locks_svc.require_holder(conn, SEAL_LOCK_KEY, user["username"])
        except HTTPException:
            conn.rollback()
            raise
        intent = db.one(conn, "SELECT * FROM shadow_curve_seals WHERE firing_id=?", (firing_id,))
        if not intent or intent["status"] != "pending":
            conn.rollback()
            raise HTTPException(status_code=400, detail="无待升正的影子封存意图")

        probe = stubs_humidity.probe(conn)
        if not probe["seal_ready"]:
            # 仍未齐套：保持影子意图原地，正式位禁写。
            conn.rollback()
            raise HTTPException(status_code=stubs_humidity.HUMIDITY_NOT_READY, detail=probe["detail"])

        payload = json.loads(intent["payload"])
        try:
            points, peak, token = _curve_snapshot(conn, firing_id)
        except HTTPException:
            conn.rollback()
            raise
        now = datetime.now(timezone.utc).isoformat()
        conn.execute(
            """
            INSERT INTO curve_seals(firing_id, seal_token, point_count, peak_c, sealed_by, sealed_at)
            VALUES (?,?,?,?,?,?)
            """,
            (firing_id, token, len(points), peak, user["username"], now),
        )
        conn.execute(
            "UPDATE firings SET sealed=1, sealed_at=?, state='sealed' WHERE id=?",
            (now, firing_id),
        )
        conn.execute("DELETE FROM shadow_curve_seals WHERE firing_id=?", (firing_id,))
        db.audit(
            conn,
            user["username"],
            "curve.seal.promote",
            f"firing:{firing_id}",
            {
                "token": token,
                "peak": peak,
                "point_count": len(points),
                "intent_token": payload["seal_token"],
            },
        )
        conn.commit()
        return db.one(conn, "SELECT * FROM curve_seals WHERE firing_id=?", (firing_id,))
    finally:
        conn.close()


@router.post("/{firing_id}/shadow-edit")
def shadow_edit(firing_id: int, body: ShadowEditIn, user=Depends(auth.current_user)):
    """封存后改点只进影子表，正式曲线不动。"""
    conn = db.connect()
    try:
        firing = db.one(conn, "SELECT * FROM firings WHERE id=?", (firing_id,))
        if not firing:
            raise HTTPException(status_code=404, detail="窑次不存在")
        if not firing["sealed"]:
            raise HTTPException(status_code=400, detail="未封存请走正式加点")
        payload = body.model_dump()
        now = datetime.now(timezone.utc).isoformat()
        cur = conn.execute(
            "INSERT INTO shadow_curve_edits(firing_id, payload, created_at, status) VALUES (?,?,?,?)",
            (firing_id, json.dumps(payload, ensure_ascii=False), now, "pending"),
        )
        db.audit(conn, user["username"], "curve.shadow", f"firing:{firing_id}", payload)
        conn.commit()
        return {"shadow_id": cur.lastrowid, "status": "pending"}
    finally:
        conn.close()
