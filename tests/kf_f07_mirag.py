"""kilnfire-07 乙路径：湿度未通只写影子封存意图，齐套后原子升正。

影子封存意图在正式区升正前不得盖戳；升正须同一事务完成迁入与清痕。
"""
from __future__ import annotations

import json

from tests._kf07_helper import acquire, curve, prepare_firing, seal, table_count


def test_humidity_down_leaves_only_shadow_seal_intent(client, auth_headers):
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=False, run_no="F-KF07-M1")
    assert acquire(client, h).status_code == 200
    before = table_count("shadow_curve_seals")

    r = seal(client, h, fid)
    assert r.status_code == 501, r.text
    assert table_count("shadow_curve_seals") == before + 1
    data = curve(client, h, fid)
    assert data["seal"] is None
    assert data["firing"]["sealed"] == 0
    assert any(s["status"] == "pending" for s in data["shadow_seals"])


def test_promote_requires_reading_and_moves_atomically(client, auth_headers):
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=False, run_no="F-KF07-M2")
    assert acquire(client, h).status_code == 200
    assert seal(client, h, fid).status_code == 501

    # 仍无读数：升正也必须 501，影子留原地。
    client.post(
        "/api/stubs/humidity", headers=h, json={"connected": True, "rh_pct": None}
    )
    blocked = client.post(
        f"/api/curves/{fid}/shadow-seal/promote", headers=h, json={}
    )
    assert blocked.status_code == 501, blocked.text
    assert table_count("shadow_curve_seals") == 1
    assert curve(client, h, fid)["seal"] is None

    client.post(
        "/api/stubs/humidity", headers=h, json={"connected": True, "rh_pct": 42}
    )
    promote = client.post(
        f"/api/curves/{fid}/shadow-seal/promote", headers=h, json={}
    )
    assert promote.status_code == 200, promote.text
    data = curve(client, h, fid)
    assert data["seal"] is not None
    assert data["firing"]["sealed"] == 1
    assert table_count("shadow_curve_seals") == 0, "升正后影子行应原子迁出"
    assert table_count("curve_seals") == 2  # 种子 1 + 本次 1

    again = client.post(
        f"/api/curves/{fid}/shadow-seal/promote", headers=h, json={}
    )
    assert again.status_code == 409


def test_promote_reseals_current_curve_not_stale_intent(client, auth_headers):
    """影子意图落库后若又加点，升正须封当前曲线，token 不得沿用旧快照。"""
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=False, run_no="F-KF07-M3")
    assert acquire(client, h).status_code == 200
    assert seal(client, h, fid).status_code == 501
    intent_token = json.loads(curve(client, h, fid)["shadow_seals"][0]["payload"])["seal_token"]

    # 湿度仍断时补一个点：正式曲线未封，仍可加点。
    p = client.post(
        f"/api/curves/{fid}/points",
        headers=h,
        json={"minute_offset": 240, "temp_c": 1100},
    )
    assert p.status_code == 200, p.text

    client.post(
        "/api/stubs/humidity", headers=h, json={"connected": True, "rh_pct": 42}
    )
    assert client.post(
        f"/api/curves/{fid}/shadow-seal/promote", headers=h, json={}
    ).status_code == 200

    seal_row = curve(client, h, fid)["seal"]
    assert seal_row["point_count"] == 4
    assert seal_row["seal_token"] != intent_token, "升正不得沿用旧快照 token"
