"""
⚙️ 종목 관리 — 추적 종목 검색·추가, 이름·영문명·뉴스 키워드 편집, 순서 변경, 삭제
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import market  # noqa: E402
import store  # noqa: E402
from common import get_stocks, inject_css, render_usage_sidebar, sidebar_nav  # noqa: E402

st.set_page_config(page_title="종목 관리 · My Invest Desk", page_icon="⚙️", layout="wide")
inject_css()
sidebar_nav()

STOCKS = get_stocks()
MARKET_LABEL = {"KR": "한국", "US": "미국"}  # 국기 이모지는 Windows에서 글자로 깨져 보여 텍스트로
EDITOR_KEY = "watchlist_editor"

search_stocks = st.cache_data(ttl=3600, show_spinner=False)(market.search_stocks)


def finish(message: str) -> None:
    """저장 후 편집 상태를 비우고 새로고침 → 다음 실행에서 알림 표시."""
    st.session_state["stocks_msg"] = message
    st.session_state.pop(EDITOR_KEY, None)
    st.rerun()


st.markdown("# ⚙️ 종목 관리")
st.markdown(
    "<span class='muted'>대시보드·뉴스 센터·AI 분석에 쓰이는 추적 종목을 관리합니다. "
    "한국(코스피·코스닥)과 미국(나스닥·뉴욕·아멕스) 상장 종목과 ETF를 추가할 수 있습니다.</span>",
    unsafe_allow_html=True,
)
if msg := st.session_state.pop("stocks_msg", None):
    st.toast(msg, icon="✅")

left, right = st.columns([1, 2.2], gap="large")

# ──────────────────────────────────────────────────────────────
# 종목 추가 (네이버 증권 검색)
# ──────────────────────────────────────────────────────────────
with left:
    st.markdown("<div class='section-title'>➕ 종목 추가</div>", unsafe_allow_html=True)
    full = len(STOCKS) >= store.MAX_STOCKS
    if full:
        st.info(f"최대 {store.MAX_STOCKS}개까지 추적할 수 있습니다. 오른쪽에서 종목을 삭제한 뒤 추가하세요.")
    query = st.text_input("종목 검색", placeholder="예) 네이버, 035420, 애플, AAPL, KODEX 200", disabled=full)
    results = search_stocks(query) if query.strip() and not full else []
    if query.strip() and not full and not results:
        st.caption("검색 결과가 없습니다. 한국·미국 상장 종목만 추가할 수 있어요.")
    if results:
        pick = st.radio(
            "검색 결과", range(len(results)), label_visibility="collapsed",
            format_func=lambda i: f"{results[i]['name']}  ·  {results[i]['ticker']}  ·  {results[i]['exchange']}"
                                  + ("  (추적 중)" if results[i]["ticker"] in STOCKS else ""),
        )
        chosen = results[pick]
        already = chosen["ticker"] in STOCKS
        if st.button("➕ 추가하기", type="primary", width="stretch", disabled=already):
            ticker, meta = store.complete_stock({"ticker": chosen["ticker"], "name": chosen["name"],
                                                 "market": chosen["market"], "news": [chosen["name"]]})
            with st.spinner(f"{chosen['name']} 시세를 확인하는 중..."):
                ok = not market.fetch_history(ticker, meta["fdr"], days=30).empty
                meta["en"] = market.english_name(ticker, meta["market"], chosen.get("reuters")) if ok else ""
            if not ok:
                st.error("시세를 불러오지 못해 추가하지 않았습니다. 잠시 후 다시 시도해 주세요.")
            else:
                STOCKS[ticker] = meta
                store.save_stocks(STOCKS)
                finish(f"{meta['name']}({ticker})을(를) 추가했습니다")
        if already:
            st.caption("이미 추적 중인 종목입니다.")
    st.caption("추가하면 대시보드 표·차트, 뉴스 센터, AI 분석에 바로 반영됩니다. "
               "보유 수량과 평단가는 대시보드 사이드바에서 입력하세요.")

# ──────────────────────────────────────────────────────────────
# 추적 중인 종목 편집
# ──────────────────────────────────────────────────────────────
with right:
    st.markdown(f"<div class='section-title'>📋 추적 중인 종목 ({len(STOCKS)}/{store.MAX_STOCKS})</div>",
                unsafe_allow_html=True)
    try:
        held = store.load_holdings(STOCKS).set_index("티커")["보유수량"]
    except Exception:
        held = pd.Series(dtype=float)

    def _held_label(t: str) -> str:
        q = float(held.get(t, 0) or 0)
        return "" if q <= 0 else (f"{q:,.0f}주" if q.is_integer() else f"{q:,.4f}".rstrip("0") + "주")

    table = pd.DataFrame({
        "순서": range(1, len(STOCKS) + 1),
        "종목명": [m["name"] for m in STOCKS.values()],
        "티커": list(STOCKS),
        "시장": [MARKET_LABEL[m["market"]] for m in STOCKS.values()],
        "영문명": [m["en"] for m in STOCKS.values()],
        "뉴스 키워드": [", ".join(m["news"]) for m in STOCKS.values()],
        "보유": [_held_label(t) for t in STOCKS],
        "삭제": False,
    })
    edited = st.data_editor(
        table, key=EDITOR_KEY, hide_index=True, width="stretch", num_rows="fixed",
        disabled=["티커", "시장", "보유"],
        column_order=["삭제", "순서", "종목명", "티커", "시장", "보유", "영문명", "뉴스 키워드"],
        column_config={
            "삭제": st.column_config.CheckboxColumn("삭제", width=62, help="체크 후 '변경 저장'을 누르면 목록에서 빠집니다"),
            "순서": st.column_config.NumberColumn("순서", min_value=1, step=1, width=64,
                                                help="숫자를 바꾸면 그 순서대로 정렬됩니다"),
            "종목명": st.column_config.TextColumn("종목명", required=True, max_chars=30, width=104,
                                               help="화면에 표시할 이름"),
            "티커": st.column_config.TextColumn("티커", width=84),
            "시장": st.column_config.TextColumn("시장", width=48),
            "보유": st.column_config.TextColumn("보유", width=58),
            "영문명": st.column_config.TextColumn("영문명", width=124, help="해외 뉴스 검색어. 비우면 국내 뉴스만 봅니다"),
            "뉴스 키워드": st.column_config.TextColumn("뉴스 키워드", width=150,
                                                  help="국내 뉴스 검색어. 쉼표(,)로 구분"),
        },
    )
    st.caption("✏️ 칸을 더블클릭해 이름·영문명·키워드·순서를 고치고, 빼려는 종목은 '삭제'에 체크한 뒤 저장하세요.")

    c1, c2 = st.columns([1, 1])
    if c1.button("💾 변경 저장", type="primary", width="stretch"):
        rows = edited.assign(_orig=range(len(edited)))
        keep = rows[~rows["삭제"].astype(bool)]
        if keep.empty:
            st.error("최소 1개 종목은 남겨야 합니다.")
        else:
            keep = keep.assign(순서=pd.to_numeric(keep["순서"], errors="coerce").fillna(999))
            keep = keep.sort_values(["순서", "_orig"])
            new_stocks = {}
            for _, r in keep.iterrows():
                old = STOCKS[r["티커"]]
                keywords = [k.strip() for k in str(r["뉴스 키워드"] or "").replace("，", ",").split(",") if k.strip()]
                _, meta = store.complete_stock({
                    "ticker": r["티커"], "market": old["market"],
                    "name": str(r["종목명"] or "").strip() or old["name"],
                    "en": str(r["영문명"] or "").strip(),
                    "news": keywords or [str(r["종목명"] or old["name"]).strip()],
                })
                new_stocks[r["티커"]] = meta
            removed = [STOCKS[t]["name"] for t in STOCKS if t not in new_stocks]
            store.save_stocks(new_stocks)
            finish("저장했습니다" + (f" · 삭제: {', '.join(removed)}" if removed else ""))
    with c2.popover("↩️ 기본 종목으로 되돌리기", width="stretch"):
        st.caption("추적 목록을 처음 6종목(삼성전자·SK하이닉스·엔비디아·팔란티어·GE버노바·로켓랩)으로 되돌립니다.")
        if st.button("되돌리기", key="reset_default"):
            store.save_stocks(store.default_stocks())
            finish("기본 종목으로 되돌렸습니다")

    st.caption("🔒 보유 수량이 있는 종목을 삭제해도 my_holdings.csv의 기록은 지워지지 않고 보관되며, "
               "다시 추가하면 그대로 복원됩니다.")

render_usage_sidebar()
