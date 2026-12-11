"""
📊 대시보드 — 관심 포트폴리오 & 실제 비중 추적 상황실 (app.py가 이 페이지를 실행)
"""
from __future__ import annotations

import re
import time
from datetime import datetime

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import streamlit as st

import ai_advisor
import pnl
import rebalance
import store
from common import (
    FLAT, DOWN, FX_FALLBACK, UP, _num, fetch_history, fetch_news, fetch_valuation, fmt_cost, get_stocks,
    inject_css, localize_titles, news_keyword_options, page, render_news_list, render_usage_sidebar,
    resolve_api_key, sidebar_nav, stock_color,
)
from common import h as esc
from market import MDD_THRESHOLD, PER_THRESHOLD, quote_from_history, signal_reasons

# ──────────────────────────────────────────────────────────────
# 기본 설정
# ──────────────────────────────────────────────────────────────
st.set_page_config(page_title="My Invest Desk", page_icon="📊", layout="wide")

HOLDINGS_FILE = store.HOLDINGS_FILE
REPORTS_DIR = store.REPORTS_DIR
MARKET_COLORS = {"한국 주식": "#3B82F6", "미국 주식": "#F59E0B"}

inject_css()
sidebar_nav()
STOCKS = get_stocks()  # 종목 관리 페이지에서 편집한 추적 종목


# ──────────────────────────────────────────────────────────────
# 유틸
# ──────────────────────────────────────────────────────────────
def color_of(v: float | None) -> str:
    if v is None or v == 0:
        return FLAT
    return UP if v > 0 else DOWN


def fmt_price(v: float | None, market: str) -> str:
    if v is None:
        return "N/A"
    return f"₩{v:,.0f}" if market == "KR" else f"${v:,.2f}"


def card(label: str, value: str, delta: str = "", delta_color: str = FLAT) -> str:
    delta_html = f'<div class="delta" style="color:{delta_color}">{delta}</div>' if delta else ""
    return f'<div class="card"><div class="label">{label}</div><div class="value">{value}</div>{delta_html}</div>'


def load_holdings() -> pd.DataFrame:
    try:
        return store.load_holdings(STOCKS)
    except Exception as exc:
        st.sidebar.warning(f"my_holdings.csv를 읽지 못해 0으로 초기화된 값을 사용합니다. ({exc})")
        return pd.DataFrame({"티커": list(STOCKS), "종목명": [m["name"] for m in STOCKS.values()],
                             "보유수량": 0.0, "평균매수단가": 0.0, "매수환율": 0.0})


# ──────────────────────────────────────────────────────────────
# 사이드바: 새로고침 + 보유 현황 입력
# ──────────────────────────────────────────────────────────────
with st.sidebar:
    st.markdown("## ⚙️ 컨트롤 패널")
    if st.button("🔄 데이터 새로고침", width="stretch"):
        st.cache_data.clear()
        st.rerun()

    st.markdown("---")
    st.markdown("### ✏️ 내 보유 현황 입력")
    st.caption("평단가는 미국 종목도 **원화(₩)** 기준으로 입력합니다. (1주당 매수 원화 금액)")

    holdings = load_holdings()
    with st.form("holdings_form"):
        new_rows = []
        for _, row in holdings.iterrows():
            meta = STOCKS[row["티커"]]
            is_kr = meta["market"] == "KR"
            st.markdown(f"**{meta['name']}** <span class='muted'>{row['티커']}</span>", unsafe_allow_html=True)
            c1, c2 = st.columns(2)
            qty = c1.number_input(
                "보유수량", min_value=0.0, value=float(row["보유수량"]), step=1.0,
                format="%.0f" if is_kr else "%.4f", key=f"qty_{row['티커']}",
            )
            avg = c2.number_input(
                "평단가 (₩)", min_value=0.0, value=float(row["평균매수단가"]),
                step=100.0, format="%.0f", key=f"avg_{row['티커']}",
            )
            fx_buy = 0.0
            if not is_kr:
                fx_buy = st.number_input(
                    "매수 환율 (₩/$, 선택)", min_value=0.0, max_value=5000.0, value=float(row["매수환율"]),
                    step=1.0, format="%.2f", key=f"fxb_{row['티커']}",
                    help="평단가로 살 때의 원/달러 환율 (여러 번 샀다면 평균 — 증권사 앱의 '매입환율'). "
                         "넣으면 손익을 주가 효과와 환율 효과로 나눠 보여줍니다. 모르면 0으로 두세요.",
                )
            new_rows.append({"티커": row["티커"], "종목명": meta["name"], "보유수량": qty, "평균매수단가": avg,
                             "매수환율": fx_buy})
        submitted = st.form_submit_button("💾 저장하기", type="primary", width="stretch")

    if submitted:
        holdings = pd.DataFrame(new_rows)
        try:
            store.save_holdings(holdings)
            st.success("my_holdings.csv에 저장했습니다.")
        except Exception as exc:
            st.error(f"저장 실패: {exc}")

    st.markdown("---")
    st.caption(f"💾 저장 위치: `{HOLDINGS_FILE.name}` · 종목 추가·삭제는 ⚙️ 종목 관리에서")
    st.caption("시세 5분 · 밸류에이션 1시간 · 뉴스 10분 캐시")


# ──────────────────────────────────────────────────────────────
# 데이터 수집
# ──────────────────────────────────────────────────────────────
with st.spinner("시장 데이터를 불러오는 중..."):
    fx_hist = fetch_history("KRW=X", "USD/KRW")  # 3년치: 미국 종목 차트 원화 환산에도 사용
    nasdaq_hist = fetch_history("^IXIC", "IXIC", days=30)
    sox_hist = fetch_history("^SOX", None, days=30)
    histories = {t: fetch_history(t, m["fdr"]) for t, m in STOCKS.items()}
    valuations = {t: fetch_valuation(t, m["naver"]) for t, m in STOCKS.items()}

fx_q = quote_from_history(fx_hist)
nasdaq_q = quote_from_history(nasdaq_hist)
sox_q = quote_from_history(sox_hist)

fx_rate = fx_q["price"]
fx_ok = fx_rate is not None
if not fx_ok:
    fx_rate = FX_FALLBACK

# 종목별 통합 데이터
rows = []
for _, h in holdings.iterrows():
    t = h["티커"]
    meta = STOCKS[t]
    q = quote_from_history(histories[t])
    v = valuations[t]
    mult = 1.0 if meta["market"] == "KR" else fx_rate
    qty, avg = float(h["보유수량"]), float(h["평균매수단가"])
    cost_krw = qty * avg  # 평단가는 모든 종목 원화 기준
    value_krw = qty * (q["price"] or 0.0) * mult
    price_krw = q["price"] * mult if q["price"] is not None else None
    pnl_pct = (value_krw / cost_krw - 1) * 100 if cost_krw > 0 and q["price"] else None
    fx_buy = float(h.get("매수환율") or 0.0)
    fx_split = pnl.split_fx(qty, avg, fx_buy, q["price"], fx_rate) if meta["market"] == "US" and fx_ok else None

    reasons = signal_reasons(q, v)
    rows.append(
        {
            "티커": t, "종목": meta["name"], "market": meta["market"],
            "price": q["price"], "price_krw": price_krw, "chg_pct": q["chg_pct"], "mdd": q["mdd"],
            "per": v["per"], "fper": v["fper"], "pbr": v["pbr"], "qty": qty, "avg": avg,
            "cost_krw": cost_krw, "value_krw": value_krw, "pnl_pct": pnl_pct,
            "fx_buy": fx_buy, "fx_split": fx_split,
            "signal": bool(reasons), "reason": " · ".join(reasons),
        }
    )
pf = pd.DataFrame(rows)
total_cost = float(pf["cost_krw"].sum())
total_value = float(pf["value_krw"].sum())
total_pnl = total_value - total_cost
total_pnl_pct = (total_pnl / total_cost * 100) if total_cost > 0 else 0.0
pf["weight"] = pf["value_krw"] / total_value * 100 if total_value > 0 else 0.0


# ──────────────────────────────────────────────────────────────
# 헤더
# ──────────────────────────────────────────────────────────────
st.markdown("# 📊 My Invest Desk")
st.markdown(
    f"<span class='muted'>관심 포트폴리오 & 실제 비중 추적 상황실 · 업데이트 {datetime.now():%Y-%m-%d %H:%M}</span>",
    unsafe_allow_html=True,
)
if not fx_ok:
    st.warning(f"원/달러 환율을 불러오지 못해 임시값 ₩{FX_FALLBACK:,.0f}을 사용합니다. 잠시 후 새로고침해 주세요.")
missing = [STOCKS[t]["name"] for t, h in histories.items() if h.empty]
if missing:
    st.warning(f"시세를 불러오지 못한 종목: {', '.join(missing)} — 해당 종목 평가금액은 0으로 계산됩니다.")

# ──────────────────────────────────────────────────────────────
# 상단: 매크로 & 계좌 요약
# ──────────────────────────────────────────────────────────────
st.markdown("<div class='section-title'>🌐 매크로 지표</div>", unsafe_allow_html=True)


def macro_card(label: str, q: dict, prefix: str = "", decimals: int = 2) -> str:
    if q["price"] is None:
        return card(label, "N/A", "데이터 없음")
    chg = q["chg_pct"]
    arrow = "▲" if (chg or 0) > 0 else ("▼" if (chg or 0) < 0 else "–")
    delta = f"{arrow} {chg:+.2f}% (전일 대비)" if chg is not None else ""
    return card(label, f"{prefix}{q['price']:,.{decimals}f}", delta, color_of(chg))


m1, m2, m3 = st.columns(3)
m1.markdown(macro_card("💱 원/달러 환율 (USD/KRW)", fx_q, "₩"), unsafe_allow_html=True)
m2.markdown(macro_card("🇺🇸 나스닥 종합지수 (^IXIC)", nasdaq_q), unsafe_allow_html=True)
m3.markdown(macro_card("🔬 필라델피아 반도체지수 (^SOX)", sox_q), unsafe_allow_html=True)

st.markdown("<div class='section-title'>💼 내 계좌 요약 (원화 환산)</div>", unsafe_allow_html=True)
a1, a2, a3, a4 = st.columns(4)
a1.markdown(card("총 투자원금", f"₩{total_cost:,.0f}", "원화 평단가 기준"), unsafe_allow_html=True)
a2.markdown(card("현재 총 평가금액", f"₩{total_value:,.0f}"), unsafe_allow_html=True)
pnl_sign = "+" if total_pnl > 0 else ("-" if total_pnl < 0 else "")
a3.markdown(
    f'<div class="card"><div class="label">총 평가손익</div>'
    f'<div class="value" style="color:{color_of(total_pnl)}">{pnl_sign}₩{abs(total_pnl):,.0f}</div></div>',
    unsafe_allow_html=True,
)
a4.markdown(
    f'<div class="card"><div class="label">총 수익률</div>'
    f'<div class="value" style="color:{color_of(total_pnl_pct)}">{total_pnl_pct:+.2f}%</div></div>',
    unsafe_allow_html=True,
)

# ──────────────────────────────────────────────────────────────
# 중단: 매수 타점 레이더 & 보유 현황표
# ──────────────────────────────────────────────────────────────
st.markdown("<div class='section-title'>🎯 매수 타점 레이더 & 보유 현황</div>", unsafe_allow_html=True)
st.caption(
    f"🟢 매수 관심 구간 조건: 52주 최고가 대비 {-MDD_THRESHOLD:.0f}% 이상 하락  또는  PER(또는 선행PER) {PER_THRESHOLD:.0f}배 이하"
)

def _fmt(v, fmt: str, na: str = "N/A") -> str:
    v = _num(v)
    return na if v is None else fmt.format(v)


def _short_reason(r: str) -> str:
    r = re.sub(r"고점대비 (-?[\d.]+)%", lambda m: f"고점 {float(m.group(1)):.0f}%", r)
    return re.sub(r"(선행)?PER ([\d.]+)배", r"\1PER \2", r) or "-"


# 값은 표시용 문자열로 미리 만들어 둠 (빈 값이 'None'으로 보이는 Streamlit 표 동작 회피)
table = pd.DataFrame(
    {
        "신호": np.where(pf["signal"], "🟢 관심", ""),
        "종목": pf["종목"],
        "현재가": [
            fmt_price(p, m) if m == "KR" or pk is None else f"{fmt_price(p, m)} (₩{pk:,.0f})"
            for p, pk, m in zip(pf["price"], pf["price_krw"], pf["market"])
        ],
        "전일비": [_fmt(v, "{:+.2f}%") for v in pf["chg_pct"]],
        "고점대비": [_fmt(v, "{:.1f}%") for v in pf["mdd"]],
        "PER": [_fmt(v, "{:.2f}") for v in pf["per"]],
        "선행PER": [_fmt(v, "{:.2f}") for v in pf["fper"]],
        "보유수량": [(f"{q:,.0f}" if float(q).is_integer() else f"{q:,.4f}".rstrip("0")) if q > 0 else "-"
                 for q in pf["qty"]],
        "평단가": [f"₩{a:,.0f}" if a > 0 else "-" for a in pf["avg"]],
        "원금": [f"₩{c:,.0f}" if c > 0 else "-" for c in pf["cost_krw"]],
        "평가금액": [f"₩{v:,.0f}" if v > 0 else "-" for v in pf["value_krw"]],
        "수익률": [_fmt(v, "{:+.2f}%", "-") for v in pf["pnl_pct"]],
        "비중": [f"{w:.1f}%" if w > 0 else "-" for w in pf["weight"]],
        "근거": [_short_reason(r) for r in pf["reason"]],
    }
)


def _table_styles(df: pd.DataFrame) -> pd.DataFrame:
    """색상은 원본 숫자(pf) 기준으로 계산."""
    css = pd.DataFrame("", index=df.index, columns=df.columns)
    for i in df.index:
        if pf.at[i, "signal"]:
            css.loc[i, :] = "background-color: rgba(34,197,94,0.14); font-weight: 600;"
        for col, key in (("전일비", "chg_pct"), ("수익률", "pnl_pct")):
            v = _num(pf.at[i, key])
            if v is not None:
                css.at[i, col] += f"color: {color_of(v)};"
        if (_num(pf.at[i, "mdd"]) or 0) <= MDD_THRESHOLD:
            css.at[i, "고점대비"] += f"color: {DOWN};"
    return css


right_cols = ["현재가", "전일비", "고점대비", "PER", "선행PER", "보유수량", "평단가", "원금", "평가금액", "수익률", "비중"]
st.dataframe(
    table.style.apply(_table_styles, axis=None),
    hide_index=True,
    width="stretch",
    column_config={
        **{c: st.column_config.TextColumn(c, alignment="right") for c in right_cols},
        "고점대비": st.column_config.TextColumn("고점대비", alignment="right", help="52주 최고가 대비 하락률"),
        "전일비": st.column_config.TextColumn("전일비", alignment="right", help="전일 대비 등락률"),
        "원금": st.column_config.TextColumn("원금", alignment="right", help="보유수량 × 평단가 (원화)"),
        "비중": st.column_config.TextColumn("비중", alignment="right", help="평가금액 기준 실제 비중"),
    },
)


# ──────────────────────────────────────────────────────────────
# 미국 주식 손익 분리: 주가 효과 vs 환율 효과
# ──────────────────────────────────────────────────────────────
def won(v: float) -> str:
    return f"{'+' if v > 0 else ('-' if v < 0 else '')}₩{abs(v):,.0f}"


def render_fx_split() -> None:
    us = pf[(pf["market"] == "US") & (pf["qty"] > 0)].reset_index(drop=True)
    if us.empty:
        return
    st.markdown("<div class='section-title'>💱 미국 주식 손익 분리 — 주가 효과 vs 환율 효과</div>", unsafe_allow_html=True)
    if not fx_ok:
        st.caption("원/달러 환율을 불러오지 못해 이번에는 나눠 계산하지 않습니다.")
        return
    has = us[[s is not None for s in us["fx_split"]]].reset_index(drop=True)
    missing = [n for n, s in zip(us["종목"], us["fx_split"]) if s is None]
    if has.empty:
        st.info("미국 주식의 원화 손익을 '주가가 올라서 번 돈'과 '환율이 올라서 번 돈'으로 나눠 볼 수 있습니다. "
                "왼쪽 **내 보유 현황 입력**에서 미국 종목의 **매수 환율**(증권사 앱의 '매입환율')을 넣고 저장하세요.")
        return

    agg = pnl.summarize(list(has["fx_split"]))
    usd_cost = sum(s["cost"] / s["fx_buy"] for s in has["fx_split"])
    avg_fx = agg["cost"] / usd_cost if usd_cost else None  # 원금 가중 평균 매수 환율
    k1, k2, k3, k4 = st.columns(4)
    k1.markdown(card("미국 주식 원화 손익", won(agg["total"]), f"원금 대비 {agg['total_pct']:+.2f}%",
                     color_of(agg["total"])), unsafe_allow_html=True)
    k2.markdown(card("📈 주가 효과", won(agg["price_effect"]), f"{agg['price_effect_pct']:+.2f}%p · 환율이 그대로였다면",
                     color_of(agg["price_effect"])), unsafe_allow_html=True)
    k3.markdown(card("💱 환율 효과", won(agg["fx_effect"]), f"{agg['fx_effect_pct']:+.2f}%p · 환율 변화가 더한 몫",
                     color_of(agg["fx_effect"])), unsafe_allow_html=True)
    fx_chg = (fx_rate / avg_fx - 1) * 100 if avg_fx else None
    k4.markdown(card("평균 매수 환율 → 현재", f"₩{avg_fx:,.0f} → ₩{fx_rate:,.0f}",
                     f"환율 {fx_chg:+.2f}%" if fx_chg is not None else "", color_of(fx_chg)), unsafe_allow_html=True)

    # 한 줄 해석
    pe, fe, tot = agg["price_effect"], agg["fx_effect"], agg["total"]
    if abs(fe) >= 1:
        msg = (f"매수 때보다 환율이 {'올라' if fe > 0 else '내려'} 원화 손익에 **₩{abs(fe):,.0f}**을 "
               f"{'더했습니다' if fe > 0 else '깎았습니다'}.")
        if pe < 0 < tot:
            msg += " 주가로는 손해지만 환율 덕분에 원화로는 이익입니다."
        elif pe > 0 > tot:
            msg += " 주가로는 이익이지만 환율 때문에 원화로는 손해입니다."
        elif tot > 0 and fe > 0:
            msg += f" 전체 이익의 **{fe / tot * 100:.0f}%**가 환율 몫입니다."
        st.markdown(msg)

    view = pd.DataFrame({
        "종목": has["종목"],
        "달러 평단": [f"${s['avg_usd']:,.2f}" for s in has["fx_split"]],
        "현재가": [f"${s['price_usd']:,.2f}" for s in has["fx_split"]],
        "달러 수익률": [f"{s['price_ret']:+.2f}%" for s in has["fx_split"]],
        "매수 → 현재 환율": [f"₩{s['fx_buy']:,.0f} → ₩{s['fx_now']:,.0f} ({s['fx_ret']:+.1f}%)" for s in has["fx_split"]],
        "주가 효과": [won(s["price_effect"]) for s in has["fx_split"]],
        "환율 효과": [won(s["fx_effect"]) for s in has["fx_split"]],
        "원화 손익": [f"{won(s['total'])} ({s['total_pct']:+.2f}%)" for s in has["fx_split"]],
    })
    keys = {"달러 수익률": "price_ret", "매수 → 현재 환율": "fx_ret", "주가 효과": "price_effect",
            "환율 효과": "fx_effect", "원화 손익": "total"}

    def _style(df: pd.DataFrame) -> pd.DataFrame:
        css = pd.DataFrame("", index=df.index, columns=df.columns)
        for i in df.index:
            for col, k in keys.items():
                css.at[i, col] = f"color: {color_of(has.at[i, 'fx_split'][k])};"
        return css

    st.dataframe(view.style.apply(_style, axis=None), hide_index=True, width="stretch",
                 column_config={c: st.column_config.TextColumn(c, alignment="right") for c in list(view.columns)[1:]})
    st.caption("주가 효과 = 수량 × (현재 달러가 − 달러 평단) × 매수 환율 · 환율 효과 = 수량 × 현재 달러가 × (현재 환율 − 매수 환율) · "
               "둘을 더하면 원화 손익과 정확히 같습니다. 달러 평단 = 원화 평단가 ÷ 매수 환율.")
    if missing:
        st.caption(f"매수 환율이나 평단가를 넣지 않아 빠진 종목: {', '.join(missing)} — "
                   "왼쪽 '내 보유 현황 입력'에서 넣을 수 있습니다.")


render_fx_split()

# ──────────────────────────────────────────────────────────────
# 하단: 좌측 비중 도넛 / 우측 차트 & 뉴스
# ──────────────────────────────────────────────────────────────
left, right = st.columns([1, 1.25], gap="large")


def donut(labels, values, colors, center_text: str) -> go.Figure:
    fig = go.Figure(
        go.Pie(
            labels=labels, values=values, hole=0.62, sort=False,
            marker=dict(colors=colors, line=dict(color="#0E1117", width=2)),
            textinfo="percent", textfont=dict(size=12, color="#FFFFFF"),
            hovertemplate="%{label}<br>₩%{value:,.0f}<br>%{percent}<extra></extra>",
        )
    )
    fig.update_layout(
        template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        height=340, margin=dict(t=10, b=10, l=10, r=10),
        legend=dict(orientation="h", y=-0.08, x=0.5, xanchor="center", font=dict(size=11)),
        annotations=[dict(text=center_text, showarrow=False, font=dict(size=13, color="#C9D1E0"))],
    )
    return fig


with left:
    st.markdown("<div class='section-title'>🍩 내 포트폴리오 실제 비중</div>", unsafe_allow_html=True)
    if total_value <= 0:
        st.info("보유 수량을 입력하면 실제 비중 차트가 표시됩니다.")
    else:
        mk = pf.assign(시장=pf["market"].map({"KR": "한국 주식", "US": "미국 주식"})).groupby("시장")["value_krw"].sum()
        mk = mk[mk > 0]
        held = pf[pf["value_krw"] > 0]
        d1, d2 = st.columns(2)
        with d1:
            st.markdown("**한국 vs 미국**")
            st.plotly_chart(
                donut(mk.index.tolist(), mk.values.tolist(), [MARKET_COLORS[k] for k in mk.index],
                      f"₩{total_value / 1e4:,.0f}만"),
                width="stretch", config={"displayModeBar": False},
            )
        with d2:
            st.markdown("**종목별 비중**")
            colors = [stock_color(STOCKS, t) for t in held["티커"]]
            st.plotly_chart(
                donut(held["종목"].tolist(), held["value_krw"].tolist(), colors, f"{len(held)}개 종목"),
                width="stretch", config={"displayModeBar": False},
            )
    brief_slot = st.container()  # AI 조율 요약 패널 자리 (페이지 맨 끝에서 채움)

with right:
    st.markdown("<div class='section-title'>📈 종목별 차트 & 뉴스 브리핑</div>", unsafe_allow_html=True)
    sel = st.selectbox(
        "종목 선택", list(STOCKS), format_func=lambda t: f"{STOCKS[t]['name']} ({t})", label_visibility="collapsed"
    )
    meta = STOCKS[sel]
    hist = histories[sel]
    sel_row = pf[pf["티커"] == sel].iloc[0]

    if hist.empty:
        st.warning("주가 데이터를 불러오지 못했습니다.")
    else:
        h = hist[["Close"]].copy()
        is_us = meta["market"] == "US"
        show_krw = True
        if is_us:
            unit = st.radio("표시 통화", ["원화(₩)", "달러($)"], horizontal=True, key="chart_ccy", label_visibility="collapsed")
            show_krw = unit.startswith("원화")
            if show_krw:
                if fx_hist.empty:
                    h["Close"] = h["Close"] * fx_rate
                    st.caption("환율 이력이 없어 현재 환율로 일괄 환산했습니다.")
                else:  # 날짜별 환율로 환산
                    fx_daily = fx_hist["Close"].reindex(h.index.union(fx_hist.index)).ffill().bfill().reindex(h.index)
                    h["Close"] = h["Close"] * fx_daily
        h["MA200"] = h["Close"].rolling(200).mean()
        h = h[h.index >= h.index[-1] - pd.Timedelta(days=730)]
        cur = "₩" if show_krw else "$"
        avg_line = sel_row["avg"] if show_krw else sel_row["avg"] / fx_rate
        fig = go.Figure()
        fig.add_trace(
            go.Scatter(x=h.index, y=h["Close"], name="종가", line=dict(color="#60A5FA", width=2),
                       hovertemplate=f"%{{x|%Y-%m-%d}}<br>{cur}%{{y:,.2f}}<extra>종가</extra>")
        )
        fig.add_trace(
            go.Scatter(x=h.index, y=h["MA200"], name="200일 이동평균", line=dict(color="#F59E0B", width=1.6, dash="dash"),
                       hovertemplate=f"{cur}%{{y:,.2f}}<extra>MA200</extra>")
        )
        if sel_row["qty"] > 0 and sel_row["avg"] > 0:
            avg_label = f"내 평단 ₩{sel_row['avg']:,.0f}" + ("" if show_krw else f" (≈${avg_line:,.2f}, 현재 환율)")
            fig.add_hline(
                y=avg_line, line=dict(color="#22C55E", width=1.5, dash="dot"),
                annotation_text=avg_label,
                annotation_position="top left", annotation_font=dict(color="#22C55E"),
            )
        fig.update_layout(
            template="plotly_dark", paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
            height=380, margin=dict(t=30, b=10, l=10, r=10), hovermode="x unified",
            legend=dict(orientation="h", y=1.08, x=0),
            xaxis=dict(showgrid=False, rangeslider=dict(visible=False)),
            yaxis=dict(gridcolor="#1F2533", tickprefix=cur),
            title=dict(text=f"{meta['name']} · 최근 2년" + (" (원화 환산)" if is_us and show_krw else ""),
                       font=dict(size=14), x=0.01, y=0.99),
        )
        st.plotly_chart(fig, width="stretch")

    # 뉴스
    st.markdown("**📰 최신 뉴스 헤드라인**")
    default_kw = list(dict.fromkeys(meta["news"]))
    options = news_keyword_options(STOCKS, default_kw)
    kws = st.multiselect("뉴스 키워드", options, default=default_kw, key=f"kw_{sel}", label_visibility="collapsed")
    query = " OR ".join(kws) if kws else meta["name"]
    news = localize_titles(fetch_news(query, 5, "ko"))
    render_news_list(news)
    if st.button("📰 뉴스 더보기 · 전문가 시각 →", width="stretch"):
        st.session_state["news_ticker_req"] = sel
        st.switch_page(page("news"))

# ──────────────────────────────────────────────────────────────
# AI 포트폴리오 어드바이저
# ──────────────────────────────────────────────────────────────
load_settings, save_settings = store.load_settings, store.save_settings


def portfolio_snapshot() -> dict:
    """분석 시점의 보유 현황 — 리밸런싱 계산기의 '리포트 이후 변화' 경고와 AI 판정 성과 추적에 사용."""
    return {
        "cash": cash_krw, "total": total_asset, "fx": fx_rate,
        "stocks": {
            r["티커"]: {"name": r["종목"], "market": r["market"], "qty": float(r["qty"]),
                       "price": _num(r["price"]), "price_krw": _num(r["price_krw"]),
                       "value_krw": float(r["value_krw"]),
                       "weight": float(r["value_krw"]) / total_asset * 100 if total_asset > 0 else 0.0}
            for _, r in pf.iterrows()
        },
    }


def build_macro_snapshot() -> pd.DataFrame:
    rows = []
    for name, ticker, fdr_code in ai_advisor.MACRO_TICKERS:
        df = fetch_history(ticker, fdr_code or None, days=400)
        if df.empty:
            continue
        c = df["Close"]
        last = float(c.iloc[-1])
        month_ago = c[c.index <= c.index[-1] - pd.Timedelta(days=30)]
        rows.append({
            "지표": name,
            "현재값": last,
            "1일(%)": (last / float(c.iloc[-2]) - 1) * 100 if len(c) > 1 else None,
            "1개월(%)": (last / float(month_ago.iloc[-1]) - 1) * 100 if not month_ago.empty else None,
            "52주고점대비(%)": (last / float(df["High"].iloc[-252:].max()) - 1) * 100,
            "기준일": c.index[-1].strftime("%Y-%m-%d"),
        })
    return pd.DataFrame(rows)


def md_safe(text: str) -> str:
    """Streamlit 마크다운에서 $가 수식으로, '15~25%'의 ~가 취소선으로 해석되지 않도록 이스케이프."""
    return text.replace("$", "\\$").replace("~", "\\~")


RISK_COLORS = [(3, "#22C55E"), (6, "#F59E0B"), (10, "#F04452")]


def render_report(res: ai_advisor.AdvisorResult, current_cash_ratio: float) -> None:
    s = res.summary
    if s:
        risk = _num(s.get("위험도"))
        cash_target = _num(s.get("권장현금비중"))
        risk_color = next((c for lim, c in RISK_COLORS if risk is not None and risk <= lim), FLAT)
        r1, r2, r3, r4 = st.columns(4)
        r1.markdown(card("시장 국면", s.get("국면", "-")), unsafe_allow_html=True)
        r2.markdown(
            f'<div class="card"><div class="label">시장 위험도</div>'
            f'<div class="value" style="color:{risk_color}">{s.get("위험도", "-")} / 10</div></div>',
            unsafe_allow_html=True,
        )
        gap = f"현재 {current_cash_ratio:.1f}%" + (
            f" → {cash_target - current_cash_ratio:+.1f}%p 조정" if cash_target is not None else ""
        )
        r3.markdown(card("권장 현금 비중", f"{s.get('권장현금비중', '-')}%", gap), unsafe_allow_html=True)
        r4.markdown(card("권장 스탠스", s.get("스탠스", "-")), unsafe_allow_html=True)
        st.write("")
    with st.container(border=True):
        st.markdown(md_safe(res.text))
    if res.sources:
        with st.expander(f"🔗 AI가 검색해 확인한 자료 {len(res.sources)}개"):
            for src in res.sources:
                st.markdown(f"- [{md_safe(src['title'])}]({src['url']})")
    cost = f" · 비용 {fmt_cost(res.cost_usd, fx_rate)}" if res.cost_usd else ""
    st.caption(f"생성 {res.created_at} · 모델 {res.model} · 웹 검색 {res.searches}회{cost} · "
               "투자 판단의 책임은 본인에게 있습니다.")


st.markdown("<div class='section-title'>🤖 AI 포트폴리오 어드바이저</div>", unsafe_allow_html=True)
st.caption("현재 포트폴리오와 매크로 지표를 AI(Claude)에게 전달하고, AI가 CPI·금리·한/미/일/중 시장·세계 정세를 "
           "웹에서 직접 확인해 현금 비중과 종목 비중 조율 방향을 제안합니다.")

settings = load_settings()
with st.container(border=True):
    c1, c2, c3 = st.columns([1.2, 1, 1])
    cash_krw = c1.number_input(
        "현재 보유 현금 (₩)", min_value=0.0, value=float(settings.get("cash_krw", 0.0)), step=100000.0, format="%.0f"
    )
    risk_options = ["보수적 (원금 보전 중시)", "중립 (균형)", "공격적 (수익 극대화)"]
    risk_profile = c2.selectbox(
        "투자 성향", risk_options, index=risk_options.index(settings["risk"]) if settings.get("risk") in risk_options else 1
    )
    modes = ai_advisor.ANALYSIS_MODES
    mode_keys = list(modes)
    saved_mode = settings.get("mode") if settings.get("mode") in modes else ai_advisor.DEFAULT_MODE
    mode = c3.selectbox(
        "분석 모드", mode_keys, index=mode_keys.index(saved_mode), format_func=lambda k: modes[k]["label"],
        help="절약(기본): Sonnet + 웹 검색 최대 8회 · 고급: Opus + 웹 검색 최대 20회. "
             "고급은 더 깊이 분석하지만 비용이 몇 배 듭니다.",
    )
    question = st.text_area(
        "AI에게 추가로 물어볼 것 (선택)",
        placeholder="예) 전쟁이 끝날 분위기인데 지금 반도체 비중을 줄이고 현금을 늘려야 할까? 다음 분할 매수 타이밍은?",
        height=80,
    )
    api_key = resolve_api_key()
    if not api_key:
        api_key = st.text_input(
            "Anthropic API 키", type="password",
            help="console.anthropic.com → API Keys에서 발급. 매번 입력하기 싫다면 .streamlit/secrets.toml에 "
                 'ANTHROPIC_API_KEY = "sk-ant-..." 로 저장하세요.',
        ) or None
    run_ai = st.button("🧠 AI 포트폴리오 분석 실행", type="primary")
    avg = ai_advisor.average_cost(ai_advisor.F_ANALYSIS, modes[mode]["model"])
    est = f"이 모드의 최근 평균 비용 {fmt_cost(avg, fx_rate)}" if avg else "실행이 끝나면 실제 비용이 표시됩니다"
    st.caption(f"1회 분석에 약 1~3분 · {est} · 요약 카드는 분석 답변에 함께 담겨 추가 비용이 없습니다.")

total_asset = total_value + cash_krw
current_cash_ratio = cash_krw / total_asset * 100 if total_asset > 0 else 0.0

if run_ai and not api_key:
    st.warning("먼저 Anthropic API 키를 입력해 주세요.")
    run_ai = False

if run_ai:
    save_settings({"cash_krw": cash_krw, "risk": risk_profile, "mode": mode})
    ai_pf = pd.DataFrame({
        "종목": pf["종목"], "티커": pf["티커"], "시장": pf["market"],
        "보유수량": pf["qty"], "평단가(원)": pf["avg"],
        "현재가(현지)": pf["price"], "현재가(원)": pf["price_krw"],
        "평가금액(원)": pf["value_krw"],
        "총자산대비비중(%)": pf["value_krw"] / total_asset * 100 if total_asset > 0 else 0.0,
        "수익률(%)": pf["pnl_pct"], "전일대비(%)": pf["chg_pct"], "52주고점대비(%)": pf["mdd"],
        "PER": pf["per"], "선행PER": pf["fper"], "PBR": pf["pbr"],
        "매수관심신호": pf["reason"].replace("", "-"),
    })
    with st.spinner("AI에게 넘길 시장 지표를 모으는 중..."):
        macro_df = build_macro_snapshot()
    user_msg = ai_advisor.build_user_message(ai_pf, macro_df, cash_krw, risk_profile, fx_rate, question)

    status = st.status("AI 분석을 시작합니다...", expanded=True)
    live = status.empty()
    last_draw = {"t": 0.0}

    def _on_text(text: str) -> None:
        now = time.time()
        if now - last_draw["t"] > 0.4:
            live.markdown(md_safe(text.split("<brief>")[0]))  # 끝에 붙는 요약 카드 JSON은 숨김
            last_draw["t"] = now

    result = ai_advisor.run_advisor(
        user_msg,
        api_key=api_key,
        mode=mode,
        on_text=_on_text,
        on_status=lambda s: status.update(label=s),
    )
    live.empty()
    if result.error:
        status.update(label="AI 분석 실패", state="error", expanded=True)
        status.error(result.error)
        if result.cost_usd:
            status.caption(f"실패 전까지 사용된 비용: {fmt_cost(result.cost_usd, fx_rate)}")
    else:
        if not result.brief:  # 답변에 요약 카드가 빠졌을 때만 Haiku로 보완 (1원 미만)
            status.update(label="📝 요약 카드 보완 중…")
            result.brief, extra = ai_advisor.make_brief(result.text, result.summary, api_key=api_key)
            result.cost_usd += extra
        result.snapshot = portfolio_snapshot()
        ai_advisor.save_report(result, REPORTS_DIR)
        status.update(
            label=f"AI 분석 완료 · 웹 검색 {result.searches}회 · 비용 {fmt_cost(result.cost_usd, fx_rate)}",
            state="complete", expanded=False,
        )
        with st.expander("AI에게 전달한 시장 지표 보기"):
            st.dataframe(macro_df, hide_index=True, width="stretch")

reports = ai_advisor.list_reports(REPORTS_DIR)
pick, res = None, None
if reports:
    labels = {p: p.stem.replace("report_", "") for p in reports}
    pick = st.selectbox(
        "저장된 분석 리포트", reports,
        format_func=lambda p: datetime.strptime(labels[p], "%Y%m%d_%H%M%S").strftime("%Y-%m-%d %H:%M 분석"),
    )
    res = ai_advisor.load_report(pick)
    if res:
        render_report(res, current_cash_ratio)
elif not run_ai:
    st.info("현금과 투자 성향을 입력하고 'AI 포트폴리오 분석 실행'을 누르면 리포트가 여기에 표시됩니다.")


# ── 좌측 '포트폴리오 비중' 아래 빈 칸: AI 조율 요약 패널 (선택된 리포트 기준) ──
ACTION_COLORS = {"확대": "#22C55E", "유지": "#8B93A7", "축소": "#F04452", "매수 대기": "#60A5FA",
                 "익절": "#F59E0B", "신규 관심": "#A855F7"}


def verdict_strip(selected: str | None) -> str:
    segs = []
    for k, v in ai_advisor.VERDICTS.items():
        on = k == selected
        style = f"background:{v['color']};border-color:{v['color']};color:#fff;font-weight:700;" if on else ""
        segs.append(f"<div class='verdict-seg' style='{style}'>{v['icon']}<br>{v['label']}</div>")
    return f"<div class='verdict-strip'>{''.join(segs)}</div>"


def render_brief_panel(res: ai_advisor.AdvisorResult | None) -> None:
    st.markdown("<div class='section-title'>🧭 AI 포트폴리오 조율 요약</div>", unsafe_allow_html=True)
    b = res.brief if res else {}
    if not b:
        if res:
            msg = "요약 카드를 만들지 못했습니다. API 키를 확인한 뒤 새로고침해 주세요."
        else:
            msg = "아래 'AI 포트폴리오 분석 실행'을 누르면 지금 내 포트폴리오가 어느 방향으로 조율돼야 하는지 여기에 요약됩니다."
        guide = "".join(
            f"<div class='act-row'><span style='width:1.4em'>{v['icon']}</span>"
            f"<b style='min-width:6.5em;color:#C9D1E0'>{v['label']}</b><span class='muted'>{v['desc']}</span></div>"
            for v in ai_advisor.VERDICTS.values()
        )
        st.markdown(
            f"{verdict_strip(None)}<div class='brief-card'><div class='brief-headline' style='color:#8B93A7'>"
            f"아직 AI 분석이 없습니다</div><div class='brief-reason'>{msg}</div>"
            f"<div style='margin-top:10px'>{guide}</div></div>",
            unsafe_allow_html=True,
        )
        return

    v = ai_advisor.VERDICTS[b["verdict"]]
    acts = "".join(
        f"<div class='act-row'><b style='min-width:5.5em;color:#E6E9EF'>{esc(a['target'])}</b>"
        f"<span class='act-badge' style='color:{ACTION_COLORS.get(a['action'], FLAT)};"
        f"border:1px solid {ACTION_COLORS.get(a['action'], FLAT)}'>{esc(a['action'])}</span>"
        f"<span class='muted'>{esc(a['detail'])}</span></div>"
        for a in b.get("actions", [])
    )
    chips = "".join(f"<span class='watch-chip'>📅 {esc(w)}</span>" for w in b.get("watch", []))
    risk = res.summary.get("위험도")
    cash = res.summary.get("권장현금비중")
    meta = " · ".join(x for x in [f"위험도 {risk}/10" if risk else "", f"권장 현금 {cash}%" if cash else ""] if x)
    st.markdown(
        f"{verdict_strip(b['verdict'])}"
        f"<div class='brief-card' style='border-left:4px solid {v['color']}'>"
        f"<div class='label' style='color:{v['color']};font-weight:700'>{v['icon']} {v['label']}"
        f"<span class='muted' style='font-weight:400'> · {meta}</span></div>"
        f"<div class='brief-headline'>{esc(b['headline'])}</div>"
        f"<div class='brief-reason'>{esc(b['reason'])}</div>"
        f"<div style='margin-top:10px'>{acts}</div>"
        f"<div style='margin-top:10px'>{chips}</div>"
        f"<div class='muted' style='margin-top:10px'>🕒 {esc(res.created_at)} 리포트 기준 · 다음 점검: {esc(b.get('next_review', '-'))}</div>"
        f"</div>",
        unsafe_allow_html=True,
    )


# 예전 리포트처럼 요약 카드가 없으면 한 번만 생성해 파일에 저장
if res and not res.brief and pick is not None and api_key:
    tried = st.session_state.setdefault("brief_tried", set())
    if str(pick) not in tried:
        tried.add(str(pick))
        with brief_slot:
            with st.spinner("AI 리포트를 요약 카드로 정리하는 중..."):
                res.brief, _ = ai_advisor.make_brief(res.text, res.summary, api_key=api_key)
        if res.brief:
            ai_advisor.update_report(pick, res)

with brief_slot:
    render_brief_panel(res)


# ──────────────────────────────────────────────────────────────
# 리밸런싱 계산기
# ──────────────────────────────────────────────────────────────
def krw_short(v: float) -> str:
    """카드용 짧은 원화 표기: 1.52억 / 1,525만 / 9,800."""
    a = abs(v)
    sign = "-" if v < 0 else ""
    if a >= 1e8:
        return f"{sign}₩{a / 1e8:,.2f}억"
    if a >= 1e5:
        return f"{sign}₩{a / 1e4:,.0f}만"
    return f"{sign}₩{a:,.0f}"


def _fmt_shares(s: float) -> str:
    return f"{abs(s):,.0f}" if float(s).is_integer() else f"{abs(s):,.4f}".rstrip("0").rstrip(".")


def render_rebalancer() -> None:
    st.markdown("<div class='section-title'>🧮 리밸런싱 계산기</div>", unsafe_allow_html=True)
    st.caption("목표 비중(현금 포함 총자산 대비 %)을 정하면 종목별로 몇 주를 사고팔아야 하는지 계산합니다. "
               f"현금은 위 AI 어드바이저의 '현재 보유 현금'(₩{cash_krw:,.0f})을 씁니다.")
    if total_asset <= 0:
        st.info("보유 수량이나 현금을 입력하면 계산할 수 있습니다.")
        return

    tickers = list(pf["티커"])
    current_w = {t: v / total_asset * 100 for t, v in zip(tickers, pf["value_krw"])}
    saved = {t: float(w) for t, w in (settings.get("rebalance_targets") or {}).items() if t in current_w}
    ai_w, ai_cash, ai_src = (rebalance.ai_targets(res.brief, res.summary, STOCKS, res.text, current_w)
                             if res else ({}, None, ""))

    presets = {"current": "현재 비중"}
    if saved:
        presets["saved"] = "저장한 목표"
    if ai_w or ai_cash is not None:
        presets["ai"] = f"AI 제안 ({res.created_at})"
    presets["equal"] = "균등 분배"
    default = "saved" if saved else ("ai" if "ai" in presets else "current")

    c1, c2, c3 = st.columns([2.4, 1, 1], vertical_alignment="bottom")
    preset = c1.segmented_control("목표 비중 시작값", list(presets), format_func=presets.get,
                                  default=default, key="rb_preset") or default
    tol = c2.number_input("허용 오차 (%p)", min_value=0.0, max_value=10.0, value=1.0, step=0.5,
                          help="목표와의 차이가 이 값보다 작은 종목은 주문하지 않습니다")
    frac = c3.toggle("미국 주식 소수점 매매", value=False, help="증권사가 소수점 매매를 지원하면 켜세요")

    if preset == "saved":
        base = {t: saved.get(t, current_w[t]) for t in tickers}
    elif preset == "ai":
        base = rebalance.fill_targets(current_w, ai_w, ai_cash)
    elif preset == "equal":
        room = 100 - current_cash_ratio
        base = {t: room / len(tickers) for t in tickers}
    else:
        base = current_w
    if preset == "ai":
        src = {"targets": "리포트의 목표 비중", "table": "리포트 '조율 제안' 표의 목표 비중(범위는 중간값)",
               "actions": "요약 카드 문구에서 읽은 목표 비중"}.get(ai_src, "AI 권장 현금 비중")
        st.caption(f"출처: {src}. AI가 정한 비중은 그대로 두고, 언급하지 않은 종목만 남는 비중에 맞춰 조정했습니다.")
        changed = rebalance.drift(rebalance.report_weights(res.snapshot, res.text, STOCKS), current_w)
        if changed:
            ex = ", ".join(f"{STOCKS[t]['name']} {a:.1f}% → {b:.1f}%" for t, a, b in changed[:3])
            st.warning(f"⚠️ 이 리포트({res.created_at}) 이후 보유 구성이 크게 바뀌었습니다 ({ex}). "
                       "목표 비중이 지금 구성과 맞지 않을 수 있으니, 새로 분석하는 것을 권합니다.")

    left_col, right_col = st.columns([1, 2.3], gap="medium")
    with left_col:
        editor = pd.DataFrame({
            "종목": pf["종목"],
            "현재": [round(current_w[t], 1) for t in tickers],
            "목표": [round(base[t], 1) for t in tickers],
        })
        edited = st.data_editor(
            editor, key=f"rb_editor_{preset}_{res.created_at if res else ''}", hide_index=True, width="stretch",
            disabled=["종목", "현재"],
            column_config={
                "현재": st.column_config.NumberColumn("현재 %", format="%.1f"),
                "목표": st.column_config.NumberColumn("목표 % ✏️", min_value=0.0, max_value=100.0, step=0.5,
                                                    format="%.1f", required=True),
            },
        )
        targets = {t: float(w or 0) for t, w in zip(tickers, edited["목표"])}
        stock_sum = sum(targets.values())
        cash_tgt = 100 - stock_sum
        color = DOWN if cash_tgt < -0.05 else FLAT
        st.markdown(f"<div class='muted'>주식 목표 합계 <b>{stock_sum:.1f}%</b> · 현금 목표 "
                    f"<b style='color:{color}'>{cash_tgt:.1f}%</b> (현재 {current_cash_ratio:.1f}%)</div>",
                    unsafe_allow_html=True)
        if st.button("💾 이 목표 비중 저장", width="stretch", disabled=cash_tgt < -0.05):
            save_settings({"rebalance_targets": {t: round(w, 2) for t, w in targets.items()}})
            st.toast("목표 비중을 저장했습니다. 다음에 '저장한 목표'로 불러올 수 있어요.", icon="✅")

    with right_col:
        if cash_tgt < -0.05:
            st.error(f"목표 비중 합계가 100%를 넘습니다 ({stock_sum:.1f}%). 현금 목표가 0% 이상이 되도록 줄여 주세요.")
            return
        cols = ["티커", "종목", "market", "qty", "price_krw", "value_krw"]
        orders, s = rebalance.compute_orders(pf[cols], cash_krw, targets, tol, frac)
        k1, k2, k3, k4 = st.columns(4)
        k1.markdown(card("총 매수", krw_short(s["buy"]),
                         f"{(orders['shares'] > 0).sum()}종목 · ₩{s['buy']:,.0f}", UP), unsafe_allow_html=True)
        k2.markdown(card("총 매도", krw_short(s["sell"]),
                         f"{(orders['shares'] < 0).sum()}종목 · ₩{s['sell']:,.0f}", DOWN), unsafe_allow_html=True)
        k3.markdown(card("주문 후 현금", krw_short(s["new_cash"]),
                         f"{s['cash_w']:.1f}% → {s['new_cash_w']:.1f}% (목표 {s['target_cash_w']:.1f}%)"),
                    unsafe_allow_html=True)
        k4.markdown(card("주문 건수", f"{s['trades']}건", f"허용 오차 ±{tol:g}%p"), unsafe_allow_html=True)
        st.write("")

        def _order(r) -> str:
            if r["shares"] > 0:
                return f"매수 {_fmt_shares(r['shares'])}주"
            if r["shares"] < 0:
                return f"매도 {_fmt_shares(r['shares'])}주"
            return "–" if _num(r["price_krw"]) else "시세 없음"

        view = pd.DataFrame({
            "종목": orders["종목"],
            "현재가": [f"₩{_num(p):,.0f}" if _num(p) else "N/A" for p in orders["price_krw"]],
            "보유": [_fmt_shares(q) if q else "-" for q in orders["qty"]],
            "현재 → 목표": [f"{c:.1f}% → {t:.1f}%" for c, t in zip(orders["cur_w"], orders["tgt_w"])],
            "주문": [_order(r) for _, r in orders.iterrows()],
            "주문 금액": [f"{'+' if a > 0 else '-'}₩{abs(a):,.0f}" if a else "-" for a in orders["amount"]],
            "주문 후 비중": [f"{w:.1f}%" for w in orders["new_w"]],
        })

        def _style(df: pd.DataFrame) -> pd.DataFrame:
            css = pd.DataFrame("", index=df.index, columns=df.columns)
            for i in df.index:
                sh = orders.at[i, "shares"]
                if sh:
                    c = UP if sh > 0 else DOWN
                    css.loc[i, ["주문", "주문 금액"]] = f"color: {c}; font-weight: 700;"
            return css

        st.dataframe(
            view.style.apply(_style, axis=None), hide_index=True, width="stretch",
            column_config={c: st.column_config.TextColumn(c, alignment="right")
                           for c in ["현재가", "보유", "현재 → 목표", "주문", "주문 금액", "주문 후 비중"]},
        )
        extra = ""
        if s["added"]:
            extra = f" 내림 계산으로 남은 현금으로 목표에 가장 모자란 종목을 {s['added']}주 더 샀습니다."
        if s["trimmed"]:
            extra += " 매도 수량을 내림한 만큼 현금이 모자라 매수 일부를 줄였습니다."
        st.caption("수수료·세금·호가 차이는 반영하지 않은 추정치입니다. 미국 주식은 현재 환율로 원화 환산했고, "
                   "주문 수량은 0주 쪽으로 내림한 뒤 목표 현금보다 남는 돈은 목표에 모자란 종목을 1주씩 더 사는 데 씁니다 "
                   "(그 1주가 목표에 더 가까워질 때만)." + extra)


render_rebalancer()

render_usage_sidebar(fx_rate)

st.markdown("---")
st.caption(
    "데이터: Yahoo Finance(yfinance) · FinanceDataReader · 네이버 금융(PER/PBR 보조) · Google News RSS. "
    "시세는 지연될 수 있으며, 본 대시보드는 투자 권유가 아닙니다."
)
