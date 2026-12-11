"""
리밸런싱 계산 — 목표 비중(총자산 대비 %)에 맞추려면 종목별로 몇 주를 사고팔아야 하는지 계산.
Streamlit 없이 동작하는 순수 계산 모듈.
"""
from __future__ import annotations

import math
import re

import pandas as pd

from market import num

CASH = "현금"
_RANGE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*(?:~|∼|-|–)\s*(\d+(?:\.\d+)?)\s*%")
_SINGLE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")


def _match_ticker(target: str, stocks: dict[str, dict]) -> str | None:
    """AI가 쓴 종목 이름/티커 → 추적 종목 티커."""
    t = re.sub(r"\s+", "", str(target)).lower()
    if not t:
        return None
    for ticker, m in stocks.items():
        names = {ticker.lower(), ticker.split(".")[0].lower(), re.sub(r"\s+", "", m["name"]).lower()}
        if t in names:
            return ticker
    for ticker, m in stocks.items():  # '하이닉스' ↔ 'SK하이닉스'처럼 부분 일치
        name = re.sub(r"\s+", "", m["name"]).lower()
        if len(t) >= 2 and (t in name or name in t):
            return ticker
    return None


def _weight_from_text(text: str, current: float | None = None) -> float | None:
    """'목표 9~14%' → 11.5, '20%' → 20, '≤3%'·'3% 이하'(상한) → min(현재, 3)."""
    text = text or ""
    m = _RANGE_RE.search(text)
    if m:
        return (float(m.group(1)) + float(m.group(2))) / 2
    m = _SINGLE_RE.search(text)
    if not m:
        return None
    w = float(m.group(1))
    if current is not None and re.search(r"[≤<]|이하|상한|최대", text):
        return min(current, w)
    return w


def parse_report_table(text: str) -> list[dict]:
    """리포트의 '조율 제안' 마크다운 표 → [{name, current, target, proposal}] (목표 비중 칸이 있는 표만)."""
    lines = [ln.strip() for ln in (text or "").splitlines()]
    out: list[dict] = []
    for i, ln in enumerate(lines):
        if not (ln.startswith("|") and "목표" in ln and "종목" in ln):
            continue
        head = [c.strip() for c in ln.strip("|").split("|")]
        try:
            i_name = next(k for k, c in enumerate(head) if "종목" in c)
            i_tgt = next(k for k, c in enumerate(head) if "목표" in c)
        except StopIteration:
            continue
        i_cur = next((k for k, c in enumerate(head) if "현재" in c), None)
        i_prop = next((k for k, c in enumerate(head) if "제안" in c), None)
        for row in lines[i + 2:]:
            if not row.startswith("|"):
                break
            cells = [c.strip().replace("**", "") for c in row.strip("|").split("|")]
            if len(cells) <= max(i_name, i_tgt):
                continue
            cur = _weight_from_text(cells[i_cur]) if i_cur is not None and i_cur < len(cells) else None
            out.append({"name": cells[i_name], "current": cur, "target": cells[i_tgt],
                        "proposal": cells[i_prop] if i_prop is not None and i_prop < len(cells) else ""})
        if out:
            break
    return out


def ai_targets(brief: dict, summary: dict, stocks: dict[str, dict], report_text: str = "",
               current: dict[str, float] | None = None) -> tuple[dict[str, float], float | None, str]:
    """
    AI 리포트 → ({티커: 목표 비중}, 현금 목표, 출처).
    출처 우선순위: 요약 카드의 숫자 targets → 리포트 본문 '조율 제안' 표 → 요약 카드 문구.
    """
    current = current or {}
    weights: dict[str, float] = {}
    cash = None
    source = ""
    for item in brief.get("targets") or []:
        try:
            w = float(item.get("weight"))
        except (TypeError, ValueError, AttributeError):
            continue
        name = str(item.get("target", ""))
        if name.strip() == CASH:
            cash = w
        elif (t := _match_ticker(name, stocks)) is not None:
            weights[t] = w
    if weights:
        source = "targets"
    if not weights:  # 예전 리포트: 본문 표의 '목표 비중' 칸
        for row in parse_report_table(report_text):
            if row["name"].strip() == CASH:
                cash = cash if cash is not None else _weight_from_text(row["target"])
            elif (t := _match_ticker(row["name"], stocks)) is not None:
                w = _weight_from_text(row["target"], current.get(t))
                if w is not None:
                    weights[t] = w
        if weights:
            source = "table"
    if not weights:  # 표도 없으면 요약 카드 문구 ('목표 9~14%')
        for a in brief.get("actions") or []:
            w = _weight_from_text(a.get("detail", ""))
            if w is None:
                continue
            if str(a.get("target", "")).strip() == CASH:
                cash = cash if cash is not None else w
            elif (t := _match_ticker(a.get("target", ""), stocks)) is not None:
                weights[t] = w
        if weights:
            source = "actions"
    if cash is None:
        try:
            cash = float(summary.get("권장현금비중"))
        except (TypeError, ValueError):
            cash = None
    return weights, cash, source


def report_weights(snapshot: dict | None, report_text: str, stocks: dict[str, dict]) -> dict[str, float]:
    """리포트 작성 당시의 종목 비중 (저장된 스냅샷 우선, 없으면 본문 표의 '현재 비중')."""
    if snapshot and snapshot.get("stocks"):
        return {t: float(v.get("weight") or 0) for t, v in snapshot["stocks"].items()}
    out = {}
    for row in parse_report_table(report_text):
        t = _match_ticker(row["name"], stocks)
        if t and row["current"] is not None:
            out[t] = row["current"]
    return out


def drift(then: dict[str, float], now: dict[str, float], threshold: float = 5.0) -> list[tuple[str, float, float]]:
    """리포트 이후 비중이 threshold(%p) 이상 바뀐 종목 [(티커, 당시, 지금)] — 큰 순."""
    out = [(t, then[t], now.get(t, 0.0)) for t in then if abs(now.get(t, 0.0) - then[t]) >= threshold]
    return sorted(out, key=lambda x: -abs(x[2] - x[1]))


def fill_targets(current: dict[str, float], ai: dict[str, float], cash_target: float | None) -> dict[str, float]:
    """
    AI가 정한 종목 비중은 그대로 두고, 언급하지 않은 종목만 남는 비중에 맞춰 비례 조정.
    (AI 비중 합계가 이미 '100 - 현금'을 넘으면 AI 비중만 비례 축소, 나머지는 0)
    """
    fixed = {t: w for t, w in ai.items() if t in current}
    others = {t: w for t, w in current.items() if t not in fixed}
    if cash_target is None:
        return {t: round(fixed.get(t, current[t]), 2) for t in current}
    room = 100.0 - cash_target - sum(fixed.values())
    if room < 0:
        scale = (100.0 - cash_target) / sum(fixed.values()) if fixed else 0.0
        out = {t: fixed[t] * scale if t in fixed else 0.0 for t in current}
    else:
        o_sum = sum(others.values())
        out = {t: fixed[t] if t in fixed else (others[t] * room / o_sum if o_sum > 0 else 0.0) for t in current}
    return {t: round(max(w, 0.0), 2) for t, w in out.items()}


def _round_shares(shares: float, fractional: bool) -> float:
    """0 쪽으로 내림 (매수는 현금을 넘지 않게, 매도는 목표보다 덜 팔게)."""
    if fractional:
        return math.trunc(shares * 10000) / 10000
    return float(math.trunc(shares))


def _settle_cash(rows: list[dict], cash: float, target_cash: float) -> tuple[int, int]:
    """
    내림 계산의 뒷정리. rows의 shares/amount/new_value를 직접 고친다. → (줄인 주문 수, 추가 매수 수)
    1) 매도를 덜 하게 내림한 탓에 매수 대금이 현금을 넘으면, 목표를 가장 많이 넘는 매수부터 줄인다.
    2) 목표 현금보다 남는 현금이 있으면, 목표에 가장 모자란 종목을 1주씩 더 산다.
       (그 1주가 그 종목을 목표에 더 가깝게 만들 때만 — 모자란 금액이 1주 가격의 절반을 넘을 때)
    """
    def spent() -> float:
        return sum(r["amount"] for r in rows)

    def add(r: dict, d: float) -> None:
        r["shares"] = round(r["shares"] + d, 4)
        r["amount"] = r["shares"] * r["price_krw"]
        r["new_value"] = r["value"] + r["amount"]

    trimmed = added = 0
    while cash - spent() < -0.5:
        buys = [r for r in rows if r["shares"] > 0]
        if not buys:
            break
        r = max(buys, key=lambda x: x["new_value"] - x["tgt_value"])
        unit = 1.0
        if r["frac"]:
            unit = min(r["shares"], math.ceil((spent() - cash) / r["price_krw"] * 10000) / 10000)
        add(r, -min(unit, r["shares"]))
        trimmed += 1
    while True:
        spare = cash - spent() - target_cash
        cands = [r for r in rows if r["buyable"] and not r["frac"] and r["price_krw"] <= spare
                 and r["tgt_value"] - r["new_value"] > r["price_krw"] / 2]
        if not cands:
            break
        add(max(cands, key=lambda x: x["tgt_value"] - x["new_value"]), 1.0)
        added += 1
    return trimmed, added


def compute_orders(
    holdings: pd.DataFrame,
    cash: float,
    targets: dict[str, float],
    tolerance: float = 1.0,
    fractional_us: bool = False,
) -> tuple[pd.DataFrame, dict]:
    """
    holdings 컬럼: 티커, 종목, market, qty, price_krw, value_krw
    targets: {티커: 목표 비중(총자산 대비 %)} — 합계가 100 이하, 나머지는 현금
    tolerance: 목표와의 차이가 이 값(%p) 미만이면 주문하지 않음
    """
    total = float(holdings["value_krw"].sum()) + cash
    rows = []
    for _, r in holdings.iterrows():
        # 시세가 없으면 pandas가 NaN으로 바꾸는데 NaN은 참으로 판정되므로 num()으로 None 처리
        t, price = r["티커"], num(r["price_krw"])
        qty, value = num(r["qty"]) or 0.0, num(r["value_krw"]) or 0.0
        cur_w = value / total * 100 if total > 0 else 0.0
        tgt_w = float(targets.get(t, cur_w))
        frac = bool(fractional_us and r["market"] == "US")
        tradable = bool(price and price > 0 and total > 0 and abs(tgt_w - cur_w) >= tolerance)
        shares = 0.0
        if tradable:
            raw = (total * tgt_w / 100 - value) / price
            shares = _round_shares(raw, frac)
            shares = max(shares, -qty)  # 가진 것보다 더 팔 수 없음
        amount = shares * (price or 0.0)
        rows.append({
            "티커": t, "종목": r["종목"], "market": r["market"], "price_krw": price, "qty": qty,
            "cur_w": cur_w, "tgt_w": tgt_w, "shares": shares, "amount": amount,
            "new_value": value + amount,
            # _settle_cash용 (아래에서 지움)
            "value": value, "tgt_value": total * tgt_w / 100, "frac": frac,
            "buyable": tradable and tgt_w > cur_w,
        })
    target_cash = total * max(0.0, 100.0 - sum(r["tgt_w"] for r in rows)) / 100
    trimmed, added = _settle_cash(rows, cash, target_cash) if total > 0 else (0, 0)
    df = pd.DataFrame(rows).drop(columns=["value", "tgt_value", "frac", "buyable"], errors="ignore")
    buy = float(df.loc[df["amount"] > 0, "amount"].sum()) if not df.empty else 0.0
    sell = float(-df.loc[df["amount"] < 0, "amount"].sum()) if not df.empty else 0.0
    new_cash = cash - buy + sell
    if not df.empty:
        df["new_w"] = df["new_value"] / total * 100 if total > 0 else 0.0
    summary = {
        "total": total, "buy": buy, "sell": sell, "cash": cash, "new_cash": new_cash,
        "cash_w": cash / total * 100 if total > 0 else 0.0,
        "new_cash_w": new_cash / total * 100 if total > 0 else 0.0,
        "target_cash_w": 100.0 - float(df["tgt_w"].sum()) if not df.empty else 100.0,
        "trades": int((df["shares"] != 0).sum()) if not df.empty else 0,
        "trimmed": trimmed, "added": added,
    }
    return df, summary
