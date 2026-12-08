"""
📊 대시보드 — 관심 포트폴리오 & 실제 비중 추적 상황실 (app.py가 이 페이지를 실행)
"""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import plotly.graph_objects as go
import requests
import streamlit as st
import yfinance as yf

import ai_advisor
from common import (
    FLAT, DOWN, FX_FALLBACK, NEWS_KEYWORDS, STOCKS, UP, HTTP_HEADERS, _num, fetch_news, fmt_cost, inject_css,
    localize_titles, page, render_news_list, render_usage_sidebar, resolve_api_key, sidebar_nav,
)
from common import h as esc

try:
    import FinanceDataReader as fdr
except Exception:  # FDR 미설치/로드 실패 시에도 앱은 동작
    fdr = None

# ──────────────────────────────────────────────────────────────
# 기본 설정
# ──────────────────────────────────────────────────────────────
st.set_page_config(page_title="My Invest Desk", page_icon="📊", layout="wide")

BASE_DIR = Path(__file__).resolve().parent.parent  # 프로젝트 루트
HOLDINGS_FILE = BASE_DIR / "my_holdings.csv"
SETTINGS_FILE = BASE_DIR / "my_settings.json"
REPORTS_DIR = BASE_DIR / "ai_reports"

MDD_THRESHOLD = -20.0  # 52주 고점 대비 -20% 이하
PER_THRESHOLD = 5.0    # PER 5배 이하

PALETTE = ["#3B82F6", "#22C55E", "#F59E0B", "#A855F7", "#EF4444", "#14B8A6"]
MARKET_COLORS = {"한국 주식": "#3B82F6", "미국 주식": "#F59E0B"}

inject_css()
sidebar_nav()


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


def _clean_history(df: pd.DataFrame | None) -> pd.DataFrame:
    if df is None or df.empty or "Close" not in df.columns:
        return pd.DataFrame()
    df = df.copy()
    df.index = pd.to_datetime(df.index)
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    df = df[~df.index.duplicated(keep="last")].sort_index()
    df = df.dropna(subset=["Close"])
    if "High" not in df.columns:
        df["High"] = df["Close"]
    return df


# ──────────────────────────────────────────────────────────────
# 데이터 로딩 (yfinance 우선 → FinanceDataReader 폴백)
# ──────────────────────────────────────────────────────────────
@st.cache_data(ttl=300, show_spinner=False)
def fetch_history(ticker: str, fdr_code: str | None, days: int = 1100) -> pd.DataFrame:
    start = date.today() - timedelta(days=days)
    df = pd.DataFrame()
    try:
        df = _clean_history(yf.Ticker(ticker).history(start=start, auto_adjust=False))
    except Exception:
        df = pd.DataFrame()
    if df.empty and fdr is not None and fdr_code:
        try:
            df = _clean_history(fdr.DataReader(fdr_code, start))
        except Exception:
            df = pd.DataFrame()
    return df


def quote_from_history(df: pd.DataFrame) -> dict:
    """현재가, 전일 대비 등락률, 52주 최고가, 고점 대비 하락률 계산."""
    out = {"price": None, "chg_pct": None, "high52": None, "mdd": None}
    if df.empty:
        return out
    close = df["Close"]
    price = _num(close.iloc[-1])
    prev = _num(close.iloc[-2]) if len(close) > 1 else None
    last_year = df[df.index >= df.index[-1] - pd.Timedelta(days=365)]
    high52 = _num(last_year["High"].max())
    out["price"] = price
    if price is not None and prev:
        out["chg_pct"] = (price / prev - 1) * 100
    if price is not None and high52:
        out["high52"] = high52
        out["mdd"] = (price / high52 - 1) * 100
    return out


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_naver_valuation(code: str) -> dict:
    """네이버 증권(모바일 API)에서 PER/PBR/추정PER 조회 — 한국 종목용."""
    out = {"per": None, "pbr": None, "fper": None}
    key_map = {"per": "per", "pbr": "pbr", "cnsPer": "fper"}
    try:
        r = requests.get(f"https://m.stock.naver.com/api/stock/{code}/integration", headers=HTTP_HEADERS, timeout=8)
        r.raise_for_status()
        for item in r.json().get("totalInfos", []):
            k = key_map.get(item.get("code"))
            if k:
                m = re.search(r"-?[\d,]+\.?\d*", str(item.get("value", "")))
                out[k] = _num(m.group().replace(",", "")) if m else None
    except Exception:
        pass
    return out


@st.cache_data(ttl=3600, show_spinner=False)
def fetch_valuation(ticker: str, naver_code: str | None) -> dict:
    """PER(trailing)/PBR/선행PER. 한국 종목은 네이버 우선, 미국 종목은 yfinance."""
    out = {"per": None, "pbr": None, "fper": None}
    if naver_code:
        out.update(fetch_naver_valuation(naver_code))
    if any(v is None for v in out.values()):
        try:
            info = yf.Ticker(ticker).info or {}
            yv = {"per": info.get("trailingPE"), "pbr": info.get("priceToBook"), "fper": info.get("forwardPE")}
            for k, v in yv.items():
                if out[k] is None:
                    out[k] = _num(v)
        except Exception:
            pass
    return out


# ──────────────────────────────────────────────────────────────
# 보유 현황 CSV
# ──────────────────────────────────────────────────────────────
def default_holdings() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "티커": list(STOCKS),
            "종목명": [m["name"] for m in STOCKS.values()],
            "보유수량": 0.0,
            "평균매수단가": 0.0,
        }
    )


def save_holdings(df: pd.DataFrame) -> None:
    df[["티커", "종목명", "보유수량", "평균매수단가"]].to_csv(HOLDINGS_FILE, index=False, encoding="utf-8-sig")


def load_holdings() -> pd.DataFrame:
    base = default_holdings()
    if not HOLDINGS_FILE.exists():
        save_holdings(base)
        return base
    try:
        saved = pd.read_csv(HOLDINGS_FILE, dtype={"티커": str}, encoding="utf-8-sig")
        saved = saved[["티커", "보유수량", "평균매수단가"]]
        merged = base[["티커", "종목명"]].merge(saved, on="티커", how="left")
        for col in ("보유수량", "평균매수단가"):
            merged[col] = pd.to_numeric(merged[col], errors="coerce").fillna(0.0).clip(lower=0)
        return merged
    except Exception as exc:
        st.sidebar.warning(f"my_holdings.csv를 읽지 못해 0으로 초기화된 값을 사용합니다. ({exc})")
        return base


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
            new_rows.append({"티커": row["티커"], "종목명": meta["name"], "보유수량": qty, "평균매수단가": avg})
        submitted = st.form_submit_button("💾 저장하기", type="primary", width="stretch")

    if submitted:
        holdings = pd.DataFrame(new_rows)
        try:
            save_holdings(holdings)
            st.success("my_holdings.csv에 저장했습니다.")
        except Exception as exc:
            st.error(f"저장 실패: {exc}")

    st.markdown("---")
    st.caption(f"💾 저장 위치: `{HOLDINGS_FILE.name}`")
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

    reasons = []
    if q["mdd"] is not None and q["mdd"] <= MDD_THRESHOLD:
        reasons.append(f"고점대비 {q['mdd']:.1f}%")
    if v["per"] is not None and 0 < v["per"] <= PER_THRESHOLD:
        reasons.append(f"PER {v['per']:.1f}배")
    elif v["fper"] is not None and 0 < v["fper"] <= PER_THRESHOLD:
        reasons.append(f"선행PER {v['fper']:.1f}배")

    rows.append(
        {
            "티커": t, "종목": meta["name"], "market": meta["market"],
            "price": q["price"], "price_krw": price_krw, "chg_pct": q["chg_pct"], "mdd": q["mdd"],
            "per": v["per"], "fper": v["fper"], "pbr": v["pbr"], "qty": qty, "avg": avg,
            "cost_krw": cost_krw, "value_krw": value_krw, "pnl_pct": pnl_pct,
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
            colors = [PALETTE[list(STOCKS).index(t)] for t in held["티커"]]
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
    options = list(dict.fromkeys(default_kw + NEWS_KEYWORDS))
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
def load_settings() -> dict:
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_settings(data: dict) -> None:
    try:
        SETTINGS_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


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

render_usage_sidebar(fx_rate)

st.markdown("---")
st.caption(
    "데이터: Yahoo Finance(yfinance) · FinanceDataReader · 네이버 금융(PER/PBR 보조) · Google News RSS. "
    "시세는 지연될 수 있으며, 본 대시보드는 투자 권유가 아닙니다."
)
