"""
대시보드(views/dashboard.py)와 뉴스 센터(views/news.py)가 함께 쓰는 설정·스타일·뉴스·비용 유틸.
"""
from __future__ import annotations

import html
import json
import os
import re
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone

import feedparser
import requests
import streamlit as st

import ai_advisor
import market
import store
from market import HTTP_HEADERS

_num = market.num  # 페이지에서 쓰는 숫자 변환 헬퍼

UP, DOWN, FLAT = "#F04452", "#3B82F6", "#8B93A7"  # 한국식: 상승 빨강 / 하락 파랑
KST = timedelta(hours=9)
# 종목 색상 (도넛·차트). 종목이 더 많으면 순환
PALETTE = ["#3B82F6", "#22C55E", "#F59E0B", "#A855F7", "#EF4444", "#14B8A6",
           "#EC4899", "#84CC16", "#06B6D4", "#F97316", "#6366F1", "#EAB308"]

CACHE_DIR = store.CACHE_DIR  # 번역 저장소·AI 사용량 기록 (git 제외)
TRANSLATIONS_FILE = CACHE_DIR / "translations.json"
TRANSLATION_LIMIT = 5000   # 저장할 최대 번역 수 (넘으면 오래된 것부터 정리)
TRANSLATE_CHUNK = 30       # 한 번에 번역 요청할 헤드라인 수
TRANSLATE_RETRY_SEC = 1800 # 번역 실패한 헤드라인은 30분 뒤에 다시 시도
FX_FALLBACK = 1400.0

# 앱 페이지 (app.py의 st.navigation에 등록)
PAGES = {
    "dashboard": {"path": "views/dashboard.py", "title": "대시보드", "icon": "📊", "url_path": "", "default": True},
    "news": {"path": "views/news.py", "title": "뉴스 센터", "icon": "📰", "url_path": "news", "default": False},
    "track": {"path": "views/track.py", "title": "판정 성과", "icon": "📈", "url_path": "track", "default": False},
    "alerts": {"path": "views/alerts.py", "title": "알림", "icon": "🔔", "url_path": "alerts", "default": False},
    "stocks": {"path": "views/stocks.py", "title": "종목 관리", "icon": "⚙️", "url_path": "stocks", "default": False},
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
        for key, p in PAGES.items():
            st.page_link(page(key), label=p["title"], icon=p["icon"])
        st.markdown("---")


# ──────────────────────────────────────────────────────────────
# 종목 & 시세 (화면용 캐시 래퍼)
# ──────────────────────────────────────────────────────────────
def get_stocks() -> dict[str, dict]:
    """추적 종목 (종목 관리 페이지에서 편집, my_watchlist.json)."""
    return store.load_stocks()


def stock_color(stocks: dict, ticker: str) -> str:
    return PALETTE[list(stocks).index(ticker) % len(PALETTE)] if ticker in stocks else FLAT


def news_keyword_options(stocks: dict, current: list[str] | None = None) -> list[str]:
    """뉴스 키워드 선택지: 현재 종목 키워드 → 다른 종목 키워드 순 (중복 제거)."""
    pool = list(current or [])
    for m in stocks.values():
        pool += m["news"]
    return list(dict.fromkeys(pool))


fetch_history = st.cache_data(ttl=300, show_spinner=False)(market.fetch_history)
fetch_valuation = st.cache_data(ttl=3600, show_spinner=False)(market.fetch_valuation)


def h(s) -> str:
    """HTML 이스케이프 + $ 수식·~ 취소선 해석 방지."""
    return html.escape(str(s)).replace("$", "&#36;").replace("~", "&#126;")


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
def fetch_stock_news(name: str, en: str, keywords: tuple[str, ...], n: int = 30, include_en: bool = True) -> list[dict]:
    """국내(키워드) + 해외(영문명) 뉴스를 합쳐 중복 제거 후 최신순 n개. 영문명이 없으면 국내 뉴스만."""
    query = " OR ".join(keywords) if keywords else name
    items = fetch_news(query, 100, "ko")
    if include_en and en:
        items = items + fetch_news(f"{en} stock", 100, "en")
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
# 번역 (헤드라인 단위로 파일에 영구 저장 → 새 기사만 번역)
# ──────────────────────────────────────────────────────────────
_TR_LOCK = threading.Lock()


@st.cache_resource(show_spinner=False)
def _translation_store() -> dict:
    """앱 프로세스 공용 번역 저장소. 시작할 때 파일에서 한 번 읽고 메모리에 유지."""
    try:
        saved = json.loads(TRANSLATIONS_FILE.read_text(encoding="utf-8"))
    except Exception:
        saved = {}
    return {"map": saved if isinstance(saved, dict) else {}, "failed": {}}


def _save_translations(tmap: dict) -> None:
    for k in list(tmap)[: max(0, len(tmap) - TRANSLATION_LIMIT)]:
        tmap.pop(k, None)
    CACHE_DIR.mkdir(exist_ok=True)
    tmp = TRANSLATIONS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(tmap, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, TRANSLATIONS_FILE)


def _untranslated(titles: list[str]) -> list[str]:
    store = _translation_store()
    now = time.time()
    return [t for t in dict.fromkeys(titles)
            if t not in store["map"] and now - store["failed"].get(t, 0) > TRANSLATE_RETRY_SEC]


def translate_titles(titles: list[str]) -> dict[str, str]:
    """영문 헤드라인 → 한국어. 저장소에 없는 헤드라인만 Haiku로 번역하고 결과를 파일에 추가."""
    store = _translation_store()
    todo = _untranslated(titles)
    key = resolve_api_key() if todo else None
    if todo and key:
        new = {}
        for i in range(0, len(todo), TRANSLATE_CHUNK):
            chunk = todo[i: i + TRANSLATE_CHUNK]
            out = ai_advisor.translate_headlines(chunk, api_key=key)
            if out:
                new.update({t: ko for t, ko in zip(chunk, out) if ko})
            else:
                store["failed"].update(dict.fromkeys(chunk, time.time()))
        if new:
            with _TR_LOCK:
                store["map"].update(new)
                try:
                    _save_translations(store["map"])
                except Exception:
                    pass
    tmap = store["map"]
    return {t: tmap[t] for t in titles if tmap.get(t)}


def localize_titles(news: list[dict]) -> list[dict]:
    """영문 헤드라인에 'title_ko'(번역)를 붙여 반환. 번역 불가 시 원문 유지."""
    en_titles = [n["title"] for n in news if ai_advisor.is_mostly_english(n["title"])]
    ko_map = {}
    if en_titles:
        pending = len(_untranslated(en_titles)) if resolve_api_key() else 0
        if pending:
            with st.spinner(f"새 영문 헤드라인 {pending}개 번역 중..."):
                ko_map = translate_titles(en_titles)
        else:
            ko_map = translate_titles(en_titles)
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


# ──────────────────────────────────────────────────────────────
# AI 사용료 표시
# ──────────────────────────────────────────────────────────────
@st.cache_data(ttl=3600, show_spinner=False)
def usd_krw() -> float:
    """비용 원화 환산용 환율 (1시간 캐시)."""
    try:
        import yfinance as yf
        close = yf.Ticker("KRW=X").history(period="5d")["Close"].dropna()
        if not close.empty:
            return float(close.iloc[-1])
    except Exception:
        pass
    return FX_FALLBACK


def fmt_cost(usd: float | None, fx: float | None = None) -> str:
    """USD 비용 → '₩523' 형식 (10원 미만은 소수점 한 자리)."""
    krw = (usd or 0.0) * (fx or usd_krw())
    return f"₩{krw:,.0f}" if krw >= 10 else f"₩{krw:,.1f}"


def render_usage_sidebar(fx: float | None = None) -> None:
    """사이드바 맨 아래: 이번 달 AI 사용료 누적 (페이지 마지막에 호출 → 이번 실행분까지 반영)."""
    fx = fx or usd_krw()
    s = ai_advisor.usage_summary()
    with st.sidebar:
        st.markdown("---")
        st.markdown("### 💳 이번 달 AI 사용료")
        st.markdown(
            f"<div class='card'><div class='label'>{datetime.now():%Y년 %m월} 누적 · {s['calls']}회 호출</div>"
            f"<div class='value'>{fmt_cost(s['total'], fx)}</div>"
            f"<div class='delta' style='color:{FLAT}'>&#36;{s['total']:{'.2f' if s['total'] >= 0.01 else '.4f'}}</div></div>",
            unsafe_allow_html=True,
        )
        rows = sorted(s["by_feature"].items(), key=lambda kv: -kv[1]["cost"])
        if rows:
            st.markdown("\n".join(f"- {k} {v['count']}회 · {fmt_cost(v['cost'], fx)}" for k, v in rows))
        st.caption("실제 사용 토큰·검색 횟수 × 공시 단가로 계산한 추정치입니다. "
                   "정확한 청구액은 Anthropic 콘솔의 Billing에서 확인하세요.")
