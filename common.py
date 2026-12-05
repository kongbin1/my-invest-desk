"""
대시보드(app.py)와 뉴스 센터(pages/news.py)가 함께 쓰는 설정·스타일·뉴스 유틸.
"""
from __future__ import annotations

import html
import os
import re
import urllib.parse
from datetime import datetime, timedelta, timezone

import feedparser
import numpy as np
import requests
import streamlit as st

import ai_advisor

# 추적 종목 (티커 → 메타). en: 해외 뉴스 검색용 영문명
STOCKS = {
    "005930.KS": {"name": "삼성전자", "en": "Samsung Electronics", "market": "KR", "fdr": "005930", "naver": "005930",
                  "news": ["삼성전자", "HBM"]},
    "000660.KS": {"name": "SK하이닉스", "en": "SK Hynix", "market": "KR", "fdr": "000660", "naver": "000660",
                  "news": ["SK하이닉스", "HBM"]},
    "NVDA": {"name": "엔비디아", "en": "Nvidia", "market": "US", "fdr": "NVDA", "naver": None, "news": ["엔비디아", "오픈AI"]},
    "PLTR": {"name": "팔란티어", "en": "Palantir", "market": "US", "fdr": "PLTR", "naver": None, "news": ["팔란티어"]},
    "GEV": {"name": "GE버노바", "en": "GE Vernova", "market": "US", "fdr": "GEV", "naver": None,
            "news": ["GE베르노바", "GE버노바"]},
    "RKLB": {"name": "로켓랩", "en": "Rocket Lab", "market": "US", "fdr": "RKLB", "naver": None, "news": ["로켓랩"]},
}
NEWS_KEYWORDS = ["HBM", "오픈AI", "엔비디아", "팔란티어", "GE베르노바", "로켓랩"]

UP, DOWN, FLAT = "#F04452", "#3B82F6", "#8B93A7"  # 한국식: 상승 빨강 / 하락 파랑
HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}
KST = timedelta(hours=9)

# 앱 페이지 (app.py의 st.navigation에 등록)
PAGES = {
    "dashboard": {"path": "views/dashboard.py", "title": "대시보드", "icon": "📊", "url_path": "", "default": True},
    "news": {"path": "views/news.py", "title": "뉴스 센터", "icon": "📰", "url_path": "news", "default": False},
}

CSS = """
<style>
  .block-container {padding-top: 2rem; padding-bottom: 2rem; max-width: 1500px;}
  h1, h2, h3 {letter-spacing: -0.02em;}
  .section-title {font-size: 1.05rem; font-weight: 700; color: #C9D1E0;
                  margin: 1.4rem 0 0.6rem; padding-left: 10px; border-left: 3px solid #3B82F6;}
  .card {background: linear-gradient(150deg, #171D2B 0%, #11151F 100%);
         border: 1px solid #242C3D; border-radius: 14px; padding: 14px 18px; height: 100%;}
  .card .label {color: #8B93A7; font-size: 0.8rem; margin-bottom: 4px;}
  .card .value {color: #F2F4F8; font-size: 1.45rem; font-weight: 700; font-variant-numeric: tabular-nums;}
  .card .delta {font-size: 0.85rem; font-weight: 600; margin-top: 2px; font-variant-numeric: tabular-nums;}
  .news-item {padding: 10px 2px; border-bottom: 1px solid #222838; display: flex; gap: 10px;}
  .news-item a {color: #E6E9EF; text-decoration: none; font-weight: 500;}
  .news-item a:hover {color: #60A5FA;}
  .news-rank {color: #5B6478; font-weight: 700; min-width: 1.8em; font-variant-numeric: tabular-nums;}
  .news-meta {color: #8B93A7; font-size: 0.75rem; margin-top: 2px;}
  .lang-tag {font-size: 0.65rem; padding: 0 6px; border-radius: 4px; border: 1px solid #334056; color: #8B93A7;
             margin-left: 4px;}
  .muted {color: #8B93A7; font-size: 0.8rem;}
  .verdict-strip {display: flex; gap: 4px; margin: 2px 0 10px;}
  .verdict-seg {flex: 1; text-align: center; padding: 6px 2px; border-radius: 8px; font-size: 0.72rem;
                line-height: 1.35; color: #5B6478; background: #141925; border: 1px solid #1F2636;}
  .brief-card {background: linear-gradient(150deg, #171D2B 0%, #11151F 100%); border: 1px solid #242C3D;
               border-radius: 14px; padding: 14px 18px; margin-bottom: 10px;}
  .brief-headline {font-size: 1.12rem; font-weight: 700; color: #F2F4F8; margin: 6px 0 4px; line-height: 1.4;}
  .brief-reason {color: #AAB2C5; font-size: 0.86rem; line-height: 1.55;}
  .act-row {display: flex; align-items: center; gap: 8px; padding: 6px 0; border-bottom: 1px solid #1E2433;
            font-size: 0.85rem;}
  .act-badge {padding: 1px 9px; border-radius: 999px; font-size: 0.72rem; font-weight: 700; white-space: nowrap;}
  .watch-chip {display: inline-block; padding: 3px 9px; margin: 3px 4px 0 0; border-radius: 999px;
               background: #1A2030; border: 1px solid #263047; font-size: 0.75rem; color: #C9D1E0;}
  .top-rank {font-size: 1.5rem; font-weight: 800; color: #F59E0B; line-height: 1;}
  .top-card a {color: #F2F4F8; text-decoration: none; font-weight: 700; font-size: 0.98rem; line-height: 1.45;}
  .top-card a:hover {color: #60A5FA;}
  .why {margin-top: 6px; padding: 6px 10px; border-radius: 8px; background: #141A27; color: #C9D1E0;
        font-size: 0.82rem; line-height: 1.5;}
  .pt-list {margin: 4px 0 0 0; padding-left: 1.1em; color: #C9D1E0; font-size: 0.84rem; line-height: 1.55;}
</style>
"""


def inject_css() -> None:
    st.markdown(CSS, unsafe_allow_html=True)


def page(key: str):
    """st.Page 객체 생성. page_link/switch_page에 경로 문자열 대신 이 객체를 넘긴다."""
    p = PAGES[key]
    kwargs = {"title": p["title"], "icon": p["icon"]}
    if p["default"]:
        kwargs["default"] = True
    else:
        kwargs["url_path"] = p["url_path"]
    return st.Page(p["path"], **kwargs)


def sidebar_nav() -> None:
    with st.sidebar:
        st.page_link(page("dashboard"), label="대시보드", icon="📊")
        st.page_link(page("news"), label="뉴스 센터", icon="📰")
        st.markdown("---")


def h(s) -> str:
    """HTML 이스케이프 + $ 수식 해석 방지."""
    return html.escape(str(s)).replace("$", "&#36;")


def _num(x) -> float | None:
    """숫자로 변환 가능하면 float, 아니면 None."""
    try:
        v = float(x)
        return None if np.isnan(v) or np.isinf(v) else v
    except (TypeError, ValueError):
        return None


def resolve_api_key() -> str | None:
    try:
        key = st.secrets.get("ANTHROPIC_API_KEY")
    except Exception:
        key = None
    return key or os.environ.get("ANTHROPIC_API_KEY")


# ──────────────────────────────────────────────────────────────
# 뉴스 수집 (Google News RSS)
# ──────────────────────────────────────────────────────────────
_RSS_LOCALE = {"ko": "hl=ko&gl=KR&ceid=KR:ko", "en": "hl=en-US&gl=US&ceid=US:en"}


@st.cache_data(ttl=600, show_spinner=False)
def fetch_news(query: str, n: int = 5, lang: str = "ko") -> list[dict]:
    url = f"https://news.google.com/rss/search?q={urllib.parse.quote(query)}&{_RSS_LOCALE[lang]}"
    try:
        r = requests.get(url, headers=HTTP_HEADERS, timeout=10)
        r.raise_for_status()
        feed = feedparser.parse(r.content)
    except Exception:
        try:
            feed = feedparser.parse(url)
        except Exception:
            return []
    items = []
    for e in feed.get("entries", []):
        published = datetime(*e.published_parsed[:6]) if e.get("published_parsed") else None  # UTC
        source = (e.get("source") or {}).get("title", "")
        title = e.get("title", "")
        if source and title.endswith(f" - {source}"):
            title = title[: -len(f" - {source}")]
        items.append({"title": title, "link": e.get("link", "#"), "source": source, "published": published,
                      "lang": lang})
    items.sort(key=lambda x: x["published"] or datetime.min, reverse=True)
    return items[:n]


def _norm(title: str) -> str:
    return re.sub(r"[^0-9a-z가-힣]", "", title.lower())[:40]


@st.cache_data(ttl=600, show_spinner=False)
def fetch_stock_news(ticker: str, keywords: tuple[str, ...], n: int = 30, include_en: bool = True) -> list[dict]:
    """국내(키워드) + 해외(영문명) 뉴스를 합쳐 중복 제거 후 최신순 n개."""
    meta = STOCKS[ticker]
    query = " OR ".join(keywords) if keywords else meta["name"]
    items = fetch_news(query, 100, "ko")
    if include_en:
        items = items + fetch_news(f"{meta['en']} stock", 100, "en")
    seen, out = set(), []
    for it in sorted(items, key=lambda x: x["published"] or datetime.min, reverse=True):
        k = _norm(it["title"])
        if k and k not in seen:
            seen.add(k)
            out.append(it)
    return out[:n]


def kst_time(published: datetime | None) -> str:
    if not published:
        return ""
    t = published + KST
    now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
    mins = int((now_utc - published).total_seconds() // 60)
    if mins < 60:
        ago = f"{max(mins, 0)}분 전"
    elif mins < 60 * 24:
        ago = f"{mins // 60}시간 전"
    else:
        ago = f"{mins // (60 * 24)}일 전"
    return f"{t:%m/%d %H:%M} · {ago}"


# ──────────────────────────────────────────────────────────────
# 번역 & 렌더링
# ──────────────────────────────────────────────────────────────
@st.cache_data(ttl=60 * 60 * 24 * 7, show_spinner=False, max_entries=500)
def translate_titles(titles: tuple[str, ...]) -> tuple[str, ...]:
    """영문 헤드라인 번역 (같은 기사 묶음은 7일간 캐시). 실패하면 원문 그대로."""
    key = resolve_api_key()
    if not key or not titles:
        return titles
    out = ai_advisor.translate_headlines(list(titles), api_key=key)
    return tuple(out) if out else titles


def localize_titles(news: list[dict]) -> list[dict]:
    """영문 헤드라인에 'title_ko'(번역)를 붙여 반환. 번역 불가 시 원문 유지."""
    en_titles = tuple(n["title"] for n in news if ai_advisor.is_mostly_english(n["title"]))
    ko_map = {}
    if en_titles:
        with st.spinner(f"영문 헤드라인 {len(en_titles)}개 번역 중..."):
            ko_map = dict(zip(en_titles, translate_titles(en_titles)))
    out = []
    for n in news:
        ko = ko_map.get(n["title"])
        out.append({**n, "title_ko": ko if ko and ko != n["title"] else None})
    return out


def news_item_html(n: dict, rank: int | None = None) -> str:
    translated = n.get("title_ko")
    title = h(translated or n["title"])
    original = f"<div class='news-meta' style='font-style:italic'>원문: {h(n['title'])}</div>" if translated else ""
    badge = " · 🌐 AI 번역" if translated else ""
    tag = "<span class='lang-tag'>해외</span>" if n.get("lang") == "en" else ""
    rank_html = f"<div class='news-rank'>{rank}</div>" if rank is not None else ""
    return (
        f"<div class='news-item'>{rank_html}<div><a href='{h(n['link'])}' target='_blank'>{title}</a>{tag}{original}"
        f"<div class='news-meta'>{h(n['source'])} · {kst_time(n['published'])}{badge}</div></div></div>"
    )


def render_news_list(news: list[dict], numbered: bool = False) -> None:
    if not news:
        st.caption("뉴스를 불러오지 못했습니다. 잠시 후 새로고침해 주세요.")
        return
    st.markdown(
        "".join(news_item_html(n, i + 1 if numbered else None) for i, n in enumerate(news)),
        unsafe_allow_html=True,
    )
