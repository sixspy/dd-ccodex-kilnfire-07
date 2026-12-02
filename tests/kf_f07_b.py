"""kilnfire-07 乙路径失败测：空桩桥页不得把湿度 501 映成齐套假绿。"""
from __future__ import annotations

from tests._kf07_helper import acquire, curve, prepare_firing, seal, table_count


def test_empty_stub_bridge_never_paints_green(client, auth_headers):
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=False, run_no="F-KF07-B1")
    assert acquire(client, h).status_code == 200
    assert table_count("curve_seals") == 1  # 种子样例窑次
    seal(client, h, fid)

    bridge = client.get("/api/stubs/bridge", headers=h).json()
    hum = bridge["humidity"]
    assert hum["connected"] is False
    assert hum["reading_ok"] is False
    assert hum["seal_ready"] is False
    assert hum["error_code"] == 501
    assert bridge["seal_ready"] is False
    assert bridge["blocking"] == ["humidity"]
    assert "测温仪" not in str(hum), "湿度 501 不得借用测温仪口径"

    page = client.get("/assets/js/views/stubs_bridge.js")
    assert page.status_code == 200
    assert "501" in page.text
    assert "齐套" in page.text


def test_bridge_reports_ready_only_when_both_connected(client, auth_headers):
    h = auth_headers()
    client.post(
        "/api/stubs/thermo", headers=h, json={"connected": True, "last_temp_c": 860}
    )
    client.post(
        "/api/stubs/humidity", headers=h, json={"connected": True, "rh_pct": 42}
    )
    bridge = client.get("/api/stubs/bridge", headers=h).json()
    assert bridge["seal_ready"] is True
    assert bridge["blocking"] == []
    assert bridge["humidity"]["error_code"] is None
