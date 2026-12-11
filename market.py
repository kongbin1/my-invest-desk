"""
시장 데이터 — 시세 이력, 밸류에이션, 매수 관심 신호, 종목 검색.
Streamlit 없이 동작 (화면에서는 common.py의 캐시 래퍼를 통해 사용).
"""
from __future__ import annotations

import re
from datetime import date, timedelta

import numpy as np
import pandas as pd
import requests
import yfinance as yf

try:
    import FinanceDataReader as fdr
except Exception:  # FDR 미설치/로드 실패 시에도 동작
    fdr = None

HTTP_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36"}

MDD_THRESHOLD = -20.0  # 52주 고점 대비 -20% 이하
PER_THRESHOLD = 5.0    # PER 5배 이하


def num(x) -> float | None:
    """숫자로 변환 가능하면 float, 아니면 None."""
    try:
        v = float(x)
        return None if np.isnan(v) or np.isinf(v) else v
    except (TypeError, ValueError):
        return None


# ──────────────────────────────────────────────────────────────
# 시세 (yfinance 우선 → FinanceDataReader 폴백)
# ──────────────────────────────────────────────────────────────
def clean_history(df: pd.DataFrame | None) -> pd.DataFrame:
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


def fetch_history(ticker: str, fdr_code: str | None, days: int = 1100) -> pd.DataFrame:
    start = date.today() - timedelta(days=days)
    try:
        df = clean_history(yf.Ticker(ticker).history(start=start, auto_adjust=False))
    except Exception:
        df = pd.DataFrame()
    if df.empty and fdr is not None and fdr_code:
        try:
            df = clean_history(fdr.DataReader(fdr_code, start))
        except Exception:
            df = pd.DataFrame()
    return df


def quote_from_history(df: pd.DataFrame) -> dict:
    """현재가, 전일 대비 등락률, 52주 최고가, 고점 대비 하락률."""
    out = {"price": None, "chg_pct": None, "high52": None, "mdd": None}
    if df.empty:
        return out
    close = df["Close"]
    price = num(close.iloc[-1])
    prev = num(close.iloc[-2]) if len(close) > 1 else None
    last_year = df[df.index >= df.index[-1] - pd.Timedelta(days=365)]
    high52 = num(last_year["High"].max())
    out["price"] = price
    if price is not None and prev:
        out["chg_pct"] = (price / prev - 1) * 100
    if price is not None and high52:
        out["high52"] = high52
        out["mdd"] = (price / high52 - 1) * 100
    return out


# ──────────────────────────────────────────────────────────────
# 밸류에이션 (국내: 네이버 우선, 미국: yfinance)
# ──────────────────────────────────────────────────────────────
def fetch_naver_valuation(code: str) -> dict:
    """네이버 증권(모바일 API)에서 PER/PBR/추정PER."""
    out = {"per": None, "pbr": None, "fper": None}
    key_map = {"per": "per", "pbr": "pbr", "cnsPer": "fper"}
    try:
        r = requests.get(f"https://m.stock.naver.com/api/stock/{code}/integration", headers=HTTP_HEADERS, timeout=8)
        r.raise_for_status()
        for item in r.json().get("totalInfos", []):
            k = key_map.get(item.get("code"))
            if k:
                m = re.search(r"-?[\d,]+\.?\d*", str(item.get("value", "")))
                out[k] = num(m.group().replace(",", "")) if m else None
    except Exception:
        pass
    return out


def fetch_valuation(ticker: str, naver_code: str | None) -> dict:
    out = {"per": None, "pbr": None, "fper": None}
    if naver_code:
        out.update(fetch_naver_valuation(naver_code))
    if any(v is None for v in out.values()):
        try:
            info = yf.Ticker(ticker).info or {}
            yv = {"per": info.get("trailingPE"), "pbr": info.get("priceToBook"), "fper": info.get("forwardPE")}
            for k, v in yv.items():
                if out[k] is None:
                    out[k] = num(v)
        except Exception:
            pass
    return out


def signal_reasons(q: dict, v: dict) -> list[str]:
    """매수 관심 구간 근거: 52주 고점 대비 -20% 이하 또는 PER(선행PER) 5배 이하."""
    reasons = []
    if q.get("mdd") is not None and q["mdd"] <= MDD_THRESHOLD:
        reasons.append(f"고점대비 {q['mdd']:.1f}%")
    if v.get("per") is not None and 0 < v["per"] <= PER_THRESHOLD:
        reasons.append(f"PER {v['per']:.1f}배")
    elif v.get("fper") is not None and 0 < v["fper"] <= PER_THRESHOLD:
        reasons.append(f"선행PER {v['fper']:.1f}배")
    return reasons


# ──────────────────────────────────────────────────────────────
# 종목 검색 (네이버 증권 자동완성 — 한글 이름·코드·미국 티커 모두 검색)
# ──────────────────────────────────────────────────────────────
EXCHANGES = {  # 네이버 거래소 코드 → (시장, yfinance 접미사)
    "KOSPI": ("KR", ".KS"), "KOSDAQ": ("KR", ".KQ"),
    "NASDAQ": ("US", ""), "NYSE": ("US", ""), "AMEX": ("US", ""),
}


def search_stocks(query: str, limit: int = 8) -> list[dict]:
    """[{ticker, name, market, exchange, reuters}] — 한국·미국 상장 종목(ETF 포함)만."""
    query = query.strip()
    if not query:
        return []
    try:
        r = requests.get("https://ac.stock.naver.com/ac", params={"q": query, "target": "stock"},
                         headers=HTTP_HEADERS, timeout=8)
        r.raise_for_status()
        items = r.json().get("items") or []
    except Exception:
        return []
    out = []
    for it in items:
        ex = it.get("typeCode")
        if ex not in EXCHANGES or not it.get("code"):
            continue
        market, suffix = EXCHANGES[ex]
        code = str(it["code"]).strip()
        ticker = f"{code}{suffix}" if market == "KR" else re.sub(r"[\s.]+", "-", code).upper()  # BRK B → BRK-B
        out.append({"ticker": ticker, "name": it.get("name") or code, "market": market,
                    "exchange": it.get("typeName") or ex, "reuters": it.get("reutersCode") or code})
    return out[:limit]


_SUFFIX_RE = re.compile(
    r"[,\s]+(inc\.?|incorporated|corp\.?|corporation|co\.?,?\s*ltd\.?|ltd\.?|limited|plc|holdings?|"
    r"company|class [a-z]|n\.?v\.?|s\.?a\.?|ag|se)$", re.IGNORECASE)


def _strip_suffix(name: str) -> str:
    prev = None
    while prev != name:
        prev, name = name, _SUFFIX_RE.sub("", name).strip(" ,")
    return name


def english_name(ticker: str, market: str, reuters: str | None = None) -> str:
    """해외 뉴스 검색용 영문명 (예: 'Apple Inc.' → 'Apple'). 못 찾으면 빈 문자열."""
    name = ""
    if market == "US" and reuters:
        try:
            r = requests.get(f"https://api.stock.naver.com/stock/{reuters}/basic", headers=HTTP_HEADERS, timeout=8)
            if r.ok:
                name = r.json().get("stockNameEng") or ""
        except Exception:
            pass
    # 국내 종목 등: Yahoo 검색 → 종목 정보 순으로 시도 (짧은 이름은 'HyundaiMtr'처럼 약어라 정식 이름 우선)
    if not name:
        try:
            for q in yf.Search(ticker, max_results=3, news_count=0).quotes:
                if str(q.get("symbol", "")).upper() == ticker.upper():
                    name = q.get("longname") or q.get("shortname") or ""
                    break
        except Exception:
            pass
    if not name:
        try:
            info = yf.Ticker(ticker).info or {}
            name = info.get("longName") or info.get("shortName") or ""
        except Exception:
            pass
    return _strip_suffix(name.strip())
