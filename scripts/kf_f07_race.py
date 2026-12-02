#!/usr/bin/env python3
"""kilnfire-07 并发双请求补跑：直打已起服务的端口。

用法：
  python scripts/kf_f07_race.py --base http://127.0.0.1:12640
退出码 0 表示两路抢「湿度封存互斥」未出现无锁双成。

两条并发面各跑一遍：
  A. 抢锁面：两路并发 acquire 同键 → 200/409，落 won/lost 两痕。
  B. 封存面：赢家持键后两路并发 seal → 恰好一笔正式戳，另一路 409。
"""
from __future__ import annotations

import argparse
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx

SEAL_KEY = "湿度封存互斥"


def _wait_ready(base: str, timeout: float = 30.0) -> None:
    """等服务起来且种子落库，避免空库竞态被判成业务失败。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/api/health", timeout=2).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        time.sleep(0.25)
    raise SystemExit(f"服务未就绪：{base}")


def _login(base: str, username: str = "chief") -> dict:
    r = httpx.post(
        f"{base}/api/login",
        json={"username": username, "password": "kiln-demo"},
        timeout=10,
    )
    r.raise_for_status()
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _new_firing(base: str, h: dict, tag: str) -> int:
    httpx.post(f"{base}/api/stubs/thermo", headers=h, json={"connected": True, "last_temp_c": 860}, timeout=10)
    httpx.post(f"{base}/api/stubs/humidity", headers=h, json={"connected": True, "rh_pct": 42}, timeout=10)
    run_no = f"F-KF07-SCRIPT-{tag}-{datetime.now(timezone.utc).strftime('%H%M%S%f')}"
    resp = httpx.post(
        f"{base}/api/firings",
        headers=h,
        json={"kiln_id": 1, "cart_id": 3, "glaze_batch_id": 1, "run_no": run_no, "target_peak_c": 1250},
        timeout=10,
    )
    assert resp.status_code == 200, resp.text
    fid = resp.json()["id"]
    for minute, temp in ((0, 30), (60, 500), (180, 1250)):
        p = httpx.post(
            f"{base}/api/curves/{fid}/points",
            headers=h,
            json={"minute_offset": minute, "temp_c": temp},
            timeout=10,
        )
        assert p.status_code == 200, p.text
    return fid


def _seal_state(base: str, h: dict, fid: int) -> tuple[int, int]:
    data = httpx.get(f"{base}/api/curves/{fid}", headers=h, timeout=10).json()
    return len(data.get("shadow_seals") or []), (1 if data.get("seal") else 0)


def _release(base: str, headers: dict) -> None:
    """清键：争用后持锁人可能是任一方，非持锁人释放会 403，逐个试即可。"""
    for hd in headers:
        r = httpx.post(f"{base}/api/locks/release", params={"lock_key": SEAL_KEY}, headers=hd, timeout=10)
        if r.status_code == 200:
            return


def _race_lock(base: str, h: dict) -> tuple[list[int], bool]:
    """两路 = 两个不同持锁人；同一人重复取锁只算续期，不算争用。"""
    h_b = _login(base, "firer")
    _release(base, [h, h_b])

    def contend(headers):
        return httpx.post(
            f"{base}/api/locks/acquire",
            headers=headers,
            json={"lock_key": SEAL_KEY, "ttl_seconds": 60},
            timeout=10,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        rs = [f.result() for f in [pool.submit(contend, h), pool.submit(contend, h_b)]]
    codes = sorted(r.status_code for r in rs)
    traces = httpx.get(f"{base}/api/locks", headers=h, timeout=10).json()["traces"]
    seen = {t["result"] for t in traces if t["lock_key"] == SEAL_KEY}
    return codes, seen == {"won", "lost"}


def _race_seal(base: str, h: dict, fid: int) -> tuple[list[int], int]:
    h_b = _login(base, "firer")
    _release(base, [h, h_b])
    win = httpx.post(
        f"{base}/api/locks/acquire",
        headers=h,
        json={"lock_key": SEAL_KEY, "ttl_seconds": 60},
        timeout=10,
    )
    assert win.status_code == 200, win.text

    def hit(_):
        return httpx.post(
            f"{base}/api/curves/{fid}/seal", headers=h, json={"lock_key": SEAL_KEY}, timeout=10
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        rs = [f.result() for f in [pool.submit(hit, i) for i in range(2)]]
    codes = sorted(r.status_code for r in rs)
    _, formal = _seal_state(base, h, fid)
    return codes, formal


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:12640")
    args = ap.parse_args()
    base = args.base.rstrip("/")
    _wait_ready(base)
    h = _login(base)

    fid_lock = _new_firing(base, h, "LOCK")
    lock_codes, traces_ok = _race_lock(base, h)
    print({"face": "lock", "firing_id": fid_lock, "codes": lock_codes, "traces_won_lost": traces_ok})
    if lock_codes != [200, 409] or not traces_ok:
        print("FAIL: 抢锁面无锁双成或未双落痕", file=sys.stderr)
        return 1

    fid_seal = _new_firing(base, h, "SEAL")
    seal_codes, formal = _race_seal(base, h, fid_seal)
    print({"face": "seal", "firing_id": fid_seal, "codes": seal_codes, "formal_seal": formal})
    if seal_codes != [200, 409] or formal != 1:
        print("FAIL: 封存面无锁双成或正式戳数不为 1", file=sys.stderr)
        return 1

    print("OK: 两路抢湿度封存互斥仅一方得锁，正式封存恰好一笔")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
