"""kilnfire-07 核心失败测：湿度探针 501 时，正式封存戳必须零新增。

湿度探针不得借用测温成功码：湿度未通时的 501 不能退化成测温仪空桩的 409，
也不能因为测温仪已接通就放行封存。
"""
from __future__ import annotations

from tests._kf07_helper import SEAL_KEY, acquire, curve, prepare_firing, seal


def test_humidity_unconnected_yields_501_and_zero_formal_seal(client, auth_headers):
    """湿度空桩未通：封存口返回 501，curve_seals / firings.sealed 均零新增。"""
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=False, run_no="F-KF07-501")
    assert acquire(client, h).status_code == 200

    r = seal(client, h, fid)
    assert r.status_code == 501, r.text
    detail = r.json()["detail"]
    assert "湿度" in detail
    # 不得借用测温仪空桩的成功/错误口径。
    assert "测温仪" not in detail

    data = curve(client, h, fid)
    assert data["seal"] is None, "湿度未通仍插入 formal 封存戳"
    assert data["firing"]["sealed"] == 0
    assert seal(client, h, fid).status_code == 501
    assert curve(client, h, fid)["seal"] is None


def test_humidity_without_reading_is_not_ready(client, auth_headers):
    """接通但无读数仍是 501：齐套=接通且可读。"""
    h = auth_headers()
    fid = prepare_firing(
        client, h, humidity_ok=True, humidity_reading=False, run_no="F-KF07-501B"
    )
    assert acquire(client, h).status_code == 200

    r = seal(client, h, fid)
    assert r.status_code == 501, r.text
    assert "湿度" in r.json()["detail"]
    data = curve(client, h, fid)
    assert data["seal"] is None
    assert data["firing"]["sealed"] == 0


def test_humidity_ready_seals_exactly_once(client, auth_headers):
    """湿度真通：正式封存恰好一笔，重复封存 409。"""
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=True, run_no="F-KF07-501C")
    assert acquire(client, h).status_code == 200

    r = seal(client, h, fid)
    assert r.status_code == 200, r.text
    assert r.json()["seal_token"]
    data = curve(client, h, fid)
    assert data["seal"] is not None
    assert data["firing"]["sealed"] == 1
    assert seal(client, h, fid).status_code == 409
    # 正式封存戳仍只有一笔（每窑次唯一）。
    later = curve(client, h, fid)["seal"]
    assert later["seal_token"] == data["seal"]["seal_token"]
