"""
📰 뉴스 센터 — 종목별 최신 뉴스 30개 + AI 전문가 시각 & 주목 뉴스 TOP 3
"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ai_advisor  # noqa: E402
from common import (  # noqa: E402
    DOWN, FLAT, NEWS_KEYWORDS, STOCKS, UP, fetch_stock_news, h, inject_css, kst_time, localize_titles,
    render_news_list, resolve_api_key, sidebar_nav,
)

st.set_page_config(page_title="뉴스 센터 · My Invest Desk", page_icon="📰", layout="wide")
inject_css()
sidebar_nav()

BRIEF_DIR = ROOT / "news_briefs"
STANCE_COLORS = {"강세": UP, "다소 강세": "#F97316", "중립": FLAT, "다소 약세": "#60A5FA", "약세": DOWN}
NEWS_COUNT = 30

with st.sidebar:
    if st.button("🔄 뉴스 새로고침", width="stretch"):
        st.cache_data.clear()
        st.rerun()
    st.caption("뉴스 10분 · 번역 7일 캐시 · AI 브리핑은 종목별로 하루 1회 저장")

# ──────────────────────────────────────────────────────────────
# 종목 선택 (대시보드 '더보기'에서 넘어오면 해당 종목으로)
# ──────────────────────────────────────────────────────────────
tickers = list(STOCKS)
if "news_ticker_req" in st.session_state:
    st.session_state["news_sel"] = st.session_state.pop("news_ticker_req")
if st.session_state.get("news_sel") not in tickers:
    st.session_state["news_sel"] = tickers[0]
if "news_last" not in st.session_state:
    st.session_state["news_last"] = st.session_state["news_sel"]

st.markdown("# 📰 뉴스 센터")
st.markdown("<span class='muted'>종목별 최신 뉴스 30개와, AI가 정리한 애널리스트·전문가 시각 및 지금 가장 주목받는 뉴스</span>",
            unsafe_allow_html=True)

picked = st.segmented_control(
    "종목", tickers, key="news_sel", format_func=lambda t: STOCKS[t]["name"], label_visibility="collapsed",
)
sel = picked or st.session_state["news_last"]  # 선택 해제 시 직전 종목 유지
st.session_state["news_last"] = sel
meta = STOCKS[sel]

f1, f2 = st.columns([3, 1])
default_kw = list(dict.fromkeys(meta["news"]))
kws = f1.multiselect(
    "국내 뉴스 검색 키워드", list(dict.fromkeys(default_kw + NEWS_KEYWORDS)), default=default_kw, key=f"newspage_kw_{sel}",
)
include_en = f2.toggle("🌍 해외 뉴스 포함", value=True, help=f"영문 검색어: '{meta['en']} stock' · 헤드라인은 AI가 번역")

with st.spinner("뉴스를 모으는 중..."):
    raw = fetch_stock_news(sel, tuple(kws), NEWS_COUNT, include_en)
news = localize_titles(raw)

left, right = st.columns([1.45, 1], gap="large")

with left:
    n_en = sum(1 for n in news if n.get("lang") == "en")
    st.markdown(
        f"<div class='section-title'>🗞️ {meta['name']} 최신 뉴스 {len(news)}개 "
        f"<span class='muted'>(국내 {len(news) - n_en} · 해외 {n_en}, 최신순 · 한국시간)</span></div>",
        unsafe_allow_html=True,
    )
    render_news_list(news, numbered=True)

ai_slot = right.container()  # 뉴스 목록을 먼저 보여준 뒤 AI 브리핑을 채움


# ──────────────────────────────────────────────────────────────
# AI 전문가 시각 & TOP 3 (종목별 하루 1회 파일 저장)
# ──────────────────────────────────────────────────────────────
def brief_path(ticker: str) -> Path:
    return BRIEF_DIR / f"{ticker.replace('.', '_')}_{datetime.now():%Y%m%d}.json"


def load_brief(ticker: str) -> dict | None:
    p = brief_path(ticker)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except Exception:
        return None


def save_brief(ticker: str, data: dict) -> None:
    BRIEF_DIR.mkdir(exist_ok=True)
    brief_path(ticker).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def render_brief(b: dict) -> None:
    stance = b.get("stance", "중립")
    color = STANCE_COLORS.get(stance, FLAT)
    bull = "".join(f"<li>{h(x)}</li>" for x in b.get("bull_points", []))
    bear = "".join(f"<li>{h(x)}</li>" for x in b.get("bear_points", []))
    st.markdown(
        f"<div class='section-title'>🧠 애널리스트·전문가 시각</div>"
        f"<div class='brief-card' style='border-left:4px solid {color}'>"
        f"<div class='label'>전문가 전반의 방향성</div>"
        f"<div class='brief-headline' style='color:{color}'>{h(stance)}</div>"
        f"<div class='brief-reason'>{h(b.get('consensus', ''))}</div>"
        f"<div class='watch-chip' style='margin-top:10px'>🎯 {h(b.get('target_price', '확인 불가'))}</div>"
        f"<div style='display:flex;gap:16px;margin-top:10px'>"
        f"<div style='flex:1'><div class='label' style='color:{UP};font-weight:700'>▲ 강세 근거</div>"
        f"<ul class='pt-list'>{bull or '<li>-</li>'}</ul></div>"
        f"<div style='flex:1'><div class='label' style='color:{DOWN};font-weight:700'>▼ 약세 근거</div>"
        f"<ul class='pt-list'>{bear or '<li>-</li>'}</ul></div></div></div>",
        unsafe_allow_html=True,
    )

    st.markdown("<div class='section-title'>🔥 지금 가장 주목받는 뉴스 TOP 3</div>", unsafe_allow_html=True)
    cards = []
    for i, t in enumerate(b.get("top_news", []), 1):
        pub = datetime.fromisoformat(t["published"]) if t.get("published") else None
        title = t.get("title_ko") or t["title"]
        orig = f"<div class='news-meta' style='font-style:italic'>원문: {h(t['title'])}</div>" if t.get("title_ko") else ""
        cards.append(
            f"<div class='brief-card top-card' style='display:flex;gap:12px'>"
            f"<div class='top-rank'>{i}</div><div style='flex:1'>"
            f"<a href='{h(t['link'])}' target='_blank'>{h(title)}</a>{orig}"
            f"<div class='news-meta'>{h(t.get('source', ''))} · {kst_time(pub)}</div>"
            f"<div class='why'>💡 {h(t.get('why', ''))}</div></div></div>"
        )
    st.markdown("".join(cards) or "<div class='muted'>선정된 뉴스가 없습니다.</div>", unsafe_allow_html=True)

    if b.get("sources"):
        with st.expander(f"🔗 AI가 검색해 확인한 자료 {len(b['sources'])}개"):
            st.markdown("\n".join(f"- [{h(s['title'])}]({s['url']})" for s in b["sources"]))


with ai_slot:
    api_key = resolve_api_key()
    brief = load_brief(sel)
    regen = False
    if brief:
        c1, c2 = st.columns([1.5, 1], vertical_alignment="center")
        c1.caption(f"🕒 {brief.get('created_at', '')} AI 브리핑 (오늘 저장본)")
        regen = c2.button("🔄 다시 분석", width="stretch")
    if (not brief or regen) and not api_key:
        st.info("AI 브리핑을 보려면 Anthropic API 키를 .streamlit/secrets.toml에 설정해 주세요.")
    elif (not brief or regen) and news:
        with st.spinner(f"AI가 {meta['name']} 애널리스트 의견을 찾고 주목 뉴스를 고르는 중... (30초~1분)"):
            new = ai_advisor.make_news_brief(meta["name"], sel, news, api_key=api_key)
        if new.get("error"):
            st.error(new["error"])
        else:
            save_brief(sel, new)
            brief = new
    if brief:
        render_brief(brief)
        st.caption("AI가 웹 검색과 뉴스 목록을 바탕으로 정리한 참고용 요약입니다. 투자 판단의 책임은 본인에게 있습니다.")
