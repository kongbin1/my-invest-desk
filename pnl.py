"""
미국 주식 원화 손익 분리 — 주가가 움직여서 번 돈(주가 효과)과 환율이 움직여서 번 돈(환율 효과).
Streamlit 없이 동작하는 순수 계산 모듈.

  원금      = 수량 × 원화 평단가                    (A = 원화 평단가, F0 = 매수 환율)
  달러 평단 = A / F0
  주가 효과 = 수량 × (현재 달러가 − 달러 평단) × F0  → 환율이 그대로였다면 났을 손익
  환율 효과 = 수량 × 현재 달러가 × (현재 환율 − F0)   → 지금 평가금액에 환율 변화가 더한 손익
  주가 효과 + 환율 효과 = 원화 평가손익 (정확히 일치)
"""
from __future__ import annotations

from market import num


def split_fx(qty: float, avg_krw: float, fx_buy: float | None, price_usd: float | None,
             fx_now: float | None) -> dict | None:
    """매수 환율·시세가 없거나 보유가 없으면 None."""
    qty, avg_krw, fx_buy, price_usd, fx_now = (num(x) for x in (qty, avg_krw, fx_buy, price_usd, fx_now))
    if not (qty and qty > 0 and avg_krw and avg_krw > 0 and fx_buy and fx_buy > 0 and price_usd and fx_now):
        return None
    cost = qty * avg_krw
    avg_usd = avg_krw / fx_buy
    price_eff = qty * (price_usd - avg_usd) * fx_buy
    fx_eff = qty * price_usd * (fx_now - fx_buy)
    return {
        "cost": cost, "avg_usd": avg_usd, "fx_buy": fx_buy, "fx_now": fx_now, "price_usd": price_usd,
        "price_effect": price_eff, "fx_effect": fx_eff, "total": price_eff + fx_eff,
        "price_ret": (price_usd / avg_usd - 1) * 100,  # 달러 기준 수익률
        "fx_ret": (fx_now / fx_buy - 1) * 100,         # 환율 변화율
        "price_effect_pct": price_eff / cost * 100, "fx_effect_pct": fx_eff / cost * 100,
        "total_pct": (price_eff + fx_eff) / cost * 100,
    }


def summarize(splits: list[dict]) -> dict | None:
    """여러 종목 합계 (원금 대비 %)."""
    splits = [s for s in splits if s]
    if not splits:
        return None
    cost = sum(s["cost"] for s in splits)
    pe = sum(s["price_effect"] for s in splits)
    fe = sum(s["fx_effect"] for s in splits)
    return {"cost": cost, "price_effect": pe, "fx_effect": fe, "total": pe + fe,
            "price_effect_pct": pe / cost * 100, "fx_effect_pct": fe / cost * 100, "total_pct": (pe + fe) / cost * 100,
            "count": len(splits)}
