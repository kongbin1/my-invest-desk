"""
AI 판정 사후 성과 추적 — 리포트 이후 보유 종목·시장이 실제로 어떻게 움직였고, 판정과 행동 제안이 맞았는지 평가.
Streamlit 없이 동작하는 순수 계산 모듈 (시세 조회 함수는 호출하는 쪽에서 넘긴다).

평가 방식
- 기준 가격: 리포트를 쓸 때 저장한 보유 현황(snapshot)의 가격. 예전 리포트처럼 없으면
  리포트 시각에 이미 확정돼 있던 마지막 종가 (한국 15:30, 미국 뉴욕 16:00 마감 기준)로 추정.
- 판정(verdict): 분할 매수는 그 뒤 보유 종목이 오르면 적중, 관망·방어는 내리면 적중,
  현 구성 유지·비중 재조정은 방향 판정이 아니므로 행동 제안으로만 평가.
- 행동 제안: 확대·신규 관심은 그 종목이 오르면 적중, 축소·익절·매수 대기는 내리면 적중
  (매수 대기 = 지금 말고 더 싸게 사자는 제안). 유지는 평가하지 않음.
- 움직임이 ±BAND% 안이면 '변동 작음'으로 적중/빗나감에 넣지 않음.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Callable
from zoneinfo import ZoneInfo

import pandas as pd

from market import num
from rebalance import CASH, _match_ticker

KST = ZoneInfo("Asia/Seoul")
CLOSE_TIME = {"KR": ("Asia/Seoul", 15, 30), "US": ("America/New_York", 16, 0)}
BENCHMARKS = {"KR": ("^KS11", "KS11", "코스피"), "US": ("^IXIC", "IXIC", "나스닥")}
FX = ("KRW=X", "USD/KRW")
BAND = 1.0  # ±1% 안의 움직임은 판단 보류

# +1: 오르면 적중, -1: 내리면 적중, 0: 방향 평가 안 함
VERDICT_DIR = {"ACCUMULATE": 1, "HOLD": 0, "REBALANCE": 0, "WAIT": -1, "DEFEND": -1}
ACTION_DIR = {"확대": 1, "신규 관심": 1, "유지": 0, "축소": -1, "익절": -1, "매수 대기": -1}

History = Callable[[str, str | None], pd.DataFrame]


def parse_time(created_at: str) -> datetime | None:
    """'2026-12-05 19:59' (한국 시간) → 시간대가 붙은 datetime."""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(created_at.strip(), fmt).replace(tzinfo=KST)
        except (ValueError, AttributeError):
            continue
    return None


def base_date(ts: datetime, market: str) -> pd.Timestamp:
    """리포트 시각에 이미 확정돼 있던 마지막 종가의 날짜 (그 시장의 현지 날짜)."""
    tz, hh, mm = CLOSE_TIME.get(market, CLOSE_TIME["KR"])
    local = ts.astimezone(ZoneInfo(tz))
    d = local.date()
    if (local.hour, local.minute) < (hh, mm):
        d -= timedelta(days=1)
    return pd.Timestamp(d)


def close_on_or_before(df: pd.DataFrame | None, day: pd.Timestamp) -> tuple[float | None, pd.Timestamp | None]:
    if df is None or df.empty:
        return None, None
    s = df.loc[df.index.normalize() <= day, "Close"]
    if s.empty:
        return None, None
    return num(s.iloc[-1]), s.index[-1].normalize()


def last_close(df: pd.DataFrame | None) -> tuple[float | None, pd.Timestamp | None]:
    if df is None or df.empty:
        return None, None
    return num(df["Close"].iloc[-1]), df.index[-1].normalize()


def pct(a: float | None, b: float | None) -> float | None:
    return (b / a - 1) * 100 if a and b else None


def judge(direction: int, ret: float | None, band: float = BAND) -> str | None:
    """'hit' 적중 / 'miss' 빗나감 / 'flat' 변동 작음 / None 평가 안 함."""
    if not direction or ret is None:
        return None
    if abs(ret) < band:
        return "flat"
    return "hit" if (ret > 0) == (direction > 0) else "miss"


def _fdr_code(ticker: str, market: str) -> str:
    return ticker.split(".")[0] if market == "KR" else ticker


def _move(df: pd.DataFrame, ts: datetime, market: str, p0: float | None = None) -> dict:
    """리포트 이후 등락. p0(리포트 당시 가격)가 없으면 기준일 종가로."""
    bday = base_date(ts, market)
    if p0 is None:
        p0, _ = close_on_or_before(df, bday)
    p1, d1 = last_close(df)
    fresh = d1 is not None and d1 > bday  # 리포트 이후 거래일이 하루라도 있어야 평가
    return {"p0": p0, "p1": p1, "ret": pct(p0, p1) if fresh else None, "fresh": fresh}


def evaluate(res, stocks: dict[str, dict], current_qty: dict[str, float], get_history: History,
             now: datetime | None = None) -> dict | None:
    """
    리포트 하나 평가. res: ai_advisor.AdvisorResult, stocks: 현재 추적 종목,
    current_qty: 현재 보유 수량 (스냅샷 없는 예전 리포트의 추정용).
    """
    ts = parse_time(res.created_at)
    if ts is None:
        return None
    now = now or datetime.now(KST)
    snap = res.snapshot or {}
    estimated = not snap.get("stocks")

    # 평가할 종목: 리포트 당시 보유(스냅샷) 또는 지금 보유(추정) + 행동 제안에 나온 종목
    universe: dict[str, dict] = {}
    if not estimated:
        for t, v in snap["stocks"].items():
            universe[t] = {"name": v.get("name") or t, "market": v.get("market") or "KR",
                           "qty": float(v.get("qty") or 0), "p0": num(v.get("price"))}
    else:
        for t, q in current_qty.items():
            if t in stocks:
                universe[t] = {"name": stocks[t]["name"], "market": stocks[t]["market"], "qty": float(q or 0), "p0": None}
    actions = (res.brief or {}).get("actions") or []
    lookup = {**{t: {"name": u["name"]} for t, u in universe.items()}, **stocks}
    for a in actions:
        t = _match_ticker(a.get("target", ""), lookup)
        if t and t not in universe and t in stocks:
            universe[t] = {"name": stocks[t]["name"], "market": stocks[t]["market"], "qty": 0.0, "p0": None}

    fx_df = get_history(*FX)
    fx0 = num(snap.get("fx")) if not estimated else None
    if fx0 is None:
        fx0, _ = close_on_or_before(fx_df, pd.Timestamp(ts.date()))
    fx1, _ = last_close(fx_df)

    rows, v0, v1, any_fresh = [], 0.0, 0.0, False
    for t, u in universe.items():
        fdr = stocks.get(t, {}).get("fdr") or _fdr_code(t, u["market"])
        m = _move(get_history(t, fdr), ts, u["market"], u["p0"])
        rows.append({"ticker": t, "name": u["name"], "market": u["market"], "qty": u["qty"], **m})
        if u["qty"] > 0 and m["p0"]:
            # 아직 거래일이 없는 종목(예: 한국 장 마감 뒤~미국 장 마감 전 리포트의 한국 종목)은 '그대로'로 넣는다
            p_end = m["p1"] if m["fresh"] and m["p1"] else m["p0"]
            fx_a, fx_b = (fx0, fx1) if u["market"] == "US" else (1.0, 1.0)
            if fx_a and fx_b:
                v0 += u["qty"] * m["p0"] * fx_a
                v1 += u["qty"] * p_end * fx_b
                any_fresh = any_fresh or m["fresh"]
    portfolio_ret = pct(v0, v1) if v0 > 0 and any_fresh else None

    bench = {}
    for mk, (tk, fdr, label) in BENCHMARKS.items():
        bench[label] = _move(get_history(tk, fdr), ts, mk)["ret"]
    bench_by_market = {mk: bench[label] for mk, (_, _, label) in BENCHMARKS.items()}
    for r in rows:
        b = bench_by_market.get(r["market"])
        r["excess"] = r["ret"] - b if r["ret"] is not None and b is not None else None

    # 판정 평가 기준: 리포트 당시 보유 종목의 원화 수익률 (보유가 없으면 두 지수 평균)
    ref = portfolio_ret
    if ref is None:
        vals = [b for b in bench.values() if b is not None]
        ref = sum(vals) / len(vals) if vals else None
    verdict = (res.brief or {}).get("verdict") or ""
    by_ticker = {r["ticker"]: r for r in rows}

    acts = []
    for a in actions:
        target, action = str(a.get("target", "")).strip(), str(a.get("action", "")).strip()
        item = {"target": target, "action": action, "detail": a.get("detail", ""),
                "ret": None, "excess": None, "eval": None, "note": ""}
        if target == CASH:  # 현금 확대 = 주식이 내리면 적중
            item["ret"] = ref
            item["eval"] = judge(-ACTION_DIR.get(action, 0), ref)
            item["note"] = "보유 종목 전체 기준"
        else:
            t = _match_ticker(target, lookup)
            r = by_ticker.get(t) if t else None
            if r is None:
                item["note"] = "추적 종목 아님"
            else:
                item.update(ret=r["ret"], excess=r["excess"], eval=judge(ACTION_DIR.get(action, 0), r["ret"]))
        acts.append(item)

    return {
        "created_at": res.created_at, "verdict": verdict, "headline": (res.brief or {}).get("headline", ""),
        "elapsed_days": (now - ts).days, "estimated": estimated,
        "has_data": any(r["fresh"] for r in rows) or any(v is not None for v in bench.values()),
        "portfolio_ret": portfolio_ret, "ref_ret": ref, "bench": bench,
        "verdict_eval": judge(VERDICT_DIR.get(verdict, 0), ref),
        "stocks": rows, "actions": acts,
    }


def scorecard(evals: list[dict]) -> dict:
    """여러 리포트의 적중 집계 (변동 작음·평가 안 함은 분모에서 뺌)."""
    def tally(results: list[str | None]) -> tuple[int, int]:
        judged = [x for x in results if x in ("hit", "miss")]
        return sum(x == "hit" for x in judged), len(judged)

    v_hit, v_n = tally([e["verdict_eval"] for e in evals])
    a_hit, a_n = tally([a["eval"] for e in evals for a in e["actions"]])
    return {"reports": len(evals), "verdict_hit": v_hit, "verdict_n": v_n, "action_hit": a_hit, "action_n": a_n}
