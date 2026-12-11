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
import store  # noqa: E402
from common import (  # noqa: E402
    DOWN, FLAT, UP, fetch_stock_news, fmt_cost, get_stocks, h, inject_css, kst_time, localize_titles,
    news_keyword_options, render_news_list, render_usage_sidebar, resolve_api_key, sidebar_nav,
)

st.set_page_config(page_title="뉴스 센터 · My Invest Desk", page_icon="📰", layout="wide")
inject_css()
sidebar_nav()

STOCKS = get_stocks()
BRIEF_DIR = store.BRIEF_DIR
STANCE_COLORS = {"강세": UP, "다소 강세": "#F97316", "중립": FLAT, "다소 약세": "#60A5FA", "약세": DOWN}
NEWS_COUNT = 30

with st.sidebar:
    if st.button("🔄 뉴스 새로고침", width="stretch"):
        st.cache_data.clear()
        st.rerun()
    st.caption("뉴스 10분 캐시 · 한 번 번역한 헤드라인은 계속 저장 · AI 브리핑은 버튼을 누를 때만 생성")

# ──────────────────────────────────────────────────────────────
# 종목 선택 (대시보드 '더보기'에서 넘어오면 해당 종목으로)
# ──────────────────────────────────────────────────────────────
tickers = list(STOCKS)
if "news_ticker_req" in st.session_state:
    st.session_state["news_sel"] = st.session_state.pop("news_ticker_req")
if st.session_state.get("news_sel") not in tickers:
    st.session_state["news_sel"] = tickers[0]
if st.session_state.get("news_last") not in tickers:  # 처음 열었거나 종목 관리에서 삭제된 경우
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
    "국내 뉴스 검색 키워드", news_keyword_options(STOCKS, default_kw), default=default_kw, key=f"newspage_kw_{sel}",
)
include_en = f2.toggle(
    "🌍 해외 뉴스 포함", value=bool(meta["en"]), disabled=not meta["en"],
    help=f"영문 검색어: '{meta['en']} stock' · 헤드라인은 AI가 번역" if meta["en"]
    else "영문명이 없어 해외 뉴스를 검색할 수 없습니다. ⚙️ 종목 관리에서 영문명을 입력하세요.",
)

with st.spinner("뉴스를 모으는 중..."):
    raw = fetch_stock_news(meta["name"], meta["en"], tuple(kws), NEWS_COUNT, include_en)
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
# AI 전문가 시각 & TOP 3 (버튼을 누를 때만 생성, 종목·날짜별 파일 저장)
# ──────────────────────────────────────────────────────────────
def brief_path(ticker: str) -> Path:
    return BRIEF_DIR / f"{ticker.replace('.', '_')}_{datetime.now():%Y%m%d}.json"


def latest_brief(ticker: str) -> tuple[dict | None, str | None]:
    """가장 최근에 저장된 브리핑과 그 날짜(YYYYMMDD). 오늘 것이 없으면 이전 저장본을 보여준다."""
    for p in sorted(BRIEF_DIR.glob(f"{ticker.replace('.', '_')}_*.json"), reverse=True):
        try:
            return json.loads(p.read_text(encoding="utf-8")), p.stem.rsplit("_", 1)[-1]
        except Exception:
            continue
    return None, None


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
    brief, brief_day = latest_brief(sel)
    avg = ai_advisor.average_cost(ai_advisor.F_NEWS, ai_advisor.MODEL_SONNET)
    cost_hint = f"Sonnet · 웹 검색 최대 {ai_advisor.NEWS_BRIEF_SEARCHES}회" + (
        f" · 최근 평균 {fmt_cost(avg)}" if avg else "")

    done = st.session_state.pop("news_brief_done", None)  # 직전 실행에서 생성 완료 → 알림
    if done is not None:
        st.toast(f"AI 브리핑 생성 완료 · 비용 {fmt_cost(done)}", icon="✅")

    if brief:
        c1, c2 = st.columns([1.5, 1], vertical_alignment="center")
        when = "오늘" if brief_day == f"{datetime.now():%Y%m%d}" else "이전 저장본"
        spent = f" · 비용 {fmt_cost(brief['cost_usd'])}" if brief.get("cost_usd") else ""
        c1.caption(f"🕒 {brief.get('created_at', '')} AI 브리핑 ({when}){spent}")
        clicked = c2.button("🔄 다시 분석", width="stretch", help=cost_hint)
    else:
        st.markdown(
            "<div class='section-title'>🧠 애널리스트·전문가 시각 & 주목 뉴스 TOP 3</div>"
            "<div class='brief-card'><div class='brief-reason'>버튼을 누르면 AI가 애널리스트 투자의견·목표주가를 "
            "웹에서 찾아 정리하고, 왼쪽 뉴스 중 주가에 가장 중요한 3개를 골라 이유와 함께 보여줍니다.<br>"
            f"<span class='muted'>{h(cost_hint)} · 누를 때만 비용이 발생합니다.</span></div></div>",
            unsafe_allow_html=True,
        )
        clicked = st.button("🧠 AI 브리핑 생성", type="primary", width="stretch")

    if clicked:
        if not api_key:
            st.warning("AI 브리핑을 만들려면 Anthropic API 키를 .streamlit/secrets.toml에 설정해 주세요.")
        elif not news:
            st.warning("분석할 뉴스가 없습니다. 키워드를 바꾸거나 잠시 후 다시 시도해 주세요.")
        else:
            with st.spinner(f"AI가 {meta['name']} 애널리스트 의견을 찾고 주목 뉴스를 고르는 중... (30초~1분)"):
                new = ai_advisor.make_news_brief(meta["name"], sel, news, api_key=api_key)
            if new.get("error"):
                st.error(new["error"])
                if new.get("cost_usd"):
                    st.caption(f"실패 전까지 사용된 비용: {fmt_cost(new['cost_usd'])}")
            else:
                save_brief(sel, new)
                st.session_state["news_brief_done"] = new.get("cost_usd", 0.0)
                st.rerun()

    if brief:
        render_brief(brief)
        st.caption("AI가 웹 검색과 뉴스 목록을 바탕으로 정리한 참고용 요약입니다. 투자 판단의 책임은 본인에게 있습니다.")

render_usage_sidebar()
