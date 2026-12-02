"""kilnfire-07 争用失败测：两路抢「湿度封存互斥」不得无锁双成。

败方只留湿度争用痕，正式封存位禁写。
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

from backend import db
from tests._kf07_helper import SEAL_KEY, acquire, curve, prepare_firing, seal


def _traces():
    conn = db.connect()
    try:
        return db.rows(
            conn,
            "SELECT * FROM contention_traces WHERE lock_key=? ORDER BY id",
            (SEAL_KEY,),
        )
    finally:
        conn.close()


def test_two_paths_race_same_key_no_double_success(client, auth_headers):
    """两路（不同持锁人）并发抢同一键：至多一方得锁，败方仅留争用痕。"""
    h_a = auth_headers("chief")
    h_b = auth_headers("firer")
    prepare_firing(client, h_a, humidity_ok=True, run_no="F-KF07-RACE1")

    def contender(headers):
        return acquire(client, headers, ttl=60)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [
            f.result()
            for f in [pool.submit(contender, h_a), pool.submit(contender, h_b)]
        ]

    codes = sorted(r.status_code for r in results)
    assert codes == [200, 409], f"无锁双成：{codes}"
    traces = _traces()
    assert len(traces) == 2, "两路抢同键必须各自留痕（won/lost）"
    assert {t["result"] for t in traces} == {"won", "lost"}


def test_loser_never_writes_formal_seal(client, auth_headers):
    """败方不得借争用后的空隙写正式封存位。"""
    h_win = auth_headers("chief")
    h_lose = auth_headers("firer")
    fid = prepare_firing(client, h_win, humidity_ok=True, run_no="F-KF07-RACE2")
    assert acquire(client, h_win, ttl=60).status_code == 200
    lost = acquire(client, h_lose, ttl=60)
    assert lost.status_code == 409, lost.text

    r = seal(client, h_lose, fid)
    assert r.status_code == 409, r.text
    assert curve(client, h_win, fid)["seal"] is None
    assert curve(client, h_win, fid)["firing"]["sealed"] == 0

    ok = seal(client, h_win, fid)
    assert ok.status_code == 200, ok.text
    assert curve(client, h_win, fid)["firing"]["sealed"] == 1
    assert sum(1 for t in _traces() if t["result"] == "lost") == 1


def test_wildcard_key_cannot_bypass_humidity_gate(client, auth_headers):
    """旁路键不得绕开湿度封存互斥：未持该键封存一律 409，零正式戳。"""
    h = auth_headers()
    fid = prepare_firing(client, h, humidity_ok=True, run_no="F-KF07-RACE3")
    acquire(client, h, key="curve-seal", ttl=60)
    assert seal(client, h, fid, key="curve-seal").status_code == 409
    assert curve(client, h, fid)["seal"] is None
    assert curve(client, h, fid)["firing"]["sealed"] == 0
