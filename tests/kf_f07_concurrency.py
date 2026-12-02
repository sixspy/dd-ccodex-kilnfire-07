"""kilnfire-07 并发双请求：湿度未通时两封存请求并发不得漏写正式戳。

配套脚本 scripts/kf_f07_race.py 直接打服务端口，口径与此处一致。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from tests._kf07_helper import SEAL_KEY, acquire, prepare_firing, seal, table_count


def _double_seal(client, h, fid):
    def hit(_):
        return seal(client, h, fid)

    with ThreadPoolExecutor(max_workers=2) as pool:
        return [f.result() for f in [pool.submit(hit, i) for i in range(2)]]


def test_double_seal_with_humidity_down_is_all_501(client, auth_headers):
    """湿度未通并发双封存：两路 501，正式封存零新增。"""
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=False, run_no="F-KF07-C1")
    assert acquire(client, h, ttl=60).status_code == 200
    before = table_count("curve_seals")

    rs = _double_seal(client, h, fid)
    assert [r.status_code for r in rs] == [501, 501]
    assert table_count("curve_seals") == before


def test_double_seal_when_ready_is_exactly_one(client, auth_headers):
    """湿度齐套并发双封存：恰好一笔正式戳，另一路 409。"""
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=True, run_no="F-KF07-C2")
    assert acquire(client, h, ttl=60).status_code == 200
    before = table_count("curve_seals")

    rs = _double_seal(client, h, fid)
    codes = sorted(r.status_code for r in rs)
    assert codes == [200, 409], f"并发双封存出现 {codes}"
    assert table_count("curve_seals") == before + 1
