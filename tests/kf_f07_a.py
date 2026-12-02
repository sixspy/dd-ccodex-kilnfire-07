"""kilnfire-07 甲路径失败测：湿度 501 仍插入 formal 封存戳即红。

甲口径：湿度真通与正式封存同一事务；未通则事务失败，正式封存零新增。
本仓选定乙路落库，但甲的失败面必须同样被堵死：正式位零新增。
"""
from __future__ import annotations

from tests._kf07_helper import acquire, curve, prepare_firing, seal, table_count


def test_humidity_501_never_inserts_formal_seal(client, auth_headers):
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=False, run_no="F-KF07-A1")
    assert acquire(client, h).status_code == 200
    before = table_count("curve_seals")

    r = seal(client, h, fid)
    assert r.status_code == 501, r.text
    assert table_count("curve_seals") == before, "湿度五零一仍插入 formal 封存戳"
    assert curve(client, h, fid)["firing"]["sealed"] == 0


def test_no_reading_501_never_inserts_formal_seal(client, auth_headers):
    h = auth_headers()
    fid = prepare_firing(
        client, h, humidity_ok=True, humidity_reading=False, run_no="F-KF07-A2"
    )
    assert acquire(client, h).status_code == 200
    before = table_count("curve_seals")
    r = seal(client, h, fid)
    assert r.status_code == 501, r.text
    assert table_count("curve_seals") == before
