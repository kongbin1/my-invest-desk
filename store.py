"""
저장소 — 추적 종목 목록, 보유 현황, 설정 파일 읽기/쓰기.
Streamlit 없이도 동작하므로 알림 스크립트(alerts.py)에서도 그대로 쓴다.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
HOLDINGS_FILE = ROOT / "my_holdings.csv"
SETTINGS_FILE = ROOT / "my_settings.json"
WATCHLIST_FILE = ROOT / "my_watchlist.json"
REPORTS_DIR = ROOT / "ai_reports"
BRIEF_DIR = ROOT / "news_briefs"
CACHE_DIR = ROOT / "cache"

MAX_STOCKS = 15  # 종목마다 시세·밸류에이션을 받아오므로 너무 많으면 첫 화면이 느려짐

# 처음 실행하거나 '기본 종목으로 초기화'할 때 쓰는 목록. en: 해외 뉴스 검색용 영문명
DEFAULT_STOCKS = [
    {"ticker": "005930.KS", "name": "삼성전자", "en": "Samsung Electronics", "market": "KR", "news": ["삼성전자", "HBM"]},
    {"ticker": "000660.KS", "name": "SK하이닉스", "en": "SK Hynix", "market": "KR", "news": ["SK하이닉스", "HBM"]},
    {"ticker": "NVDA", "name": "엔비디아", "en": "Nvidia", "market": "US", "news": ["엔비디아", "오픈AI"]},
    {"ticker": "PLTR", "name": "팔란티어", "en": "Palantir", "market": "US", "news": ["팔란티어"]},
    {"ticker": "GEV", "name": "GE버노바", "en": "GE Vernova", "market": "US", "news": ["GE베르노바", "GE버노바"]},
    {"ticker": "RKLB", "name": "로켓랩", "en": "Rocket Lab", "market": "US", "news": ["로켓랩"]},
]

HOLDING_COLS = ["티커", "종목명", "보유수량", "평균매수단가", "매수환율"]
NUMERIC_HOLDING_COLS = ["보유수량", "평균매수단가", "매수환율"]  # 매수환율: 미국 종목만, 0 = 입력 안 함


# ──────────────────────────────────────────────────────────────
# 공통 JSON 입출력
# ──────────────────────────────────────────────────────────────
def read_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def write_json(path: Path, data) -> None:
    """임시 파일에 쓴 뒤 교체 → 쓰는 도중 앱이 꺼져도 파일이 깨지지 않음."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def load_settings() -> dict:
    data = read_json(SETTINGS_FILE, {})
    return data if isinstance(data, dict) else {}


def save_settings(data: dict) -> None:
    """기존 설정에 덮어써 병합 (다른 화면이 저장한 값은 유지)."""
    try:
        write_json(SETTINGS_FILE, {**load_settings(), **data})
    except Exception:
        pass


# ──────────────────────────────────────────────────────────────
# 추적 종목
# ──────────────────────────────────────────────────────────────
def complete_stock(item: dict) -> tuple[str, dict]:
    """저장 형식 → 앱에서 쓰는 메타 (fdr·naver 코드는 티커에서 계산)."""
    ticker = str(item["ticker"]).strip().upper()
    market = item.get("market") or ("KR" if ticker.endswith((".KS", ".KQ")) else "US")
    code = ticker.split(".")[0] if market == "KR" else ticker
    name = str(item.get("name") or ticker).strip()
    news = [str(k).strip() for k in item.get("news") or [] if str(k).strip()] or [name]
    return ticker, {
        "name": name,
        "en": str(item.get("en") or "").strip(),
        "market": market,
        "fdr": code,
        "naver": code if market == "KR" else None,
        "news": list(dict.fromkeys(news)),
    }


def load_stocks() -> dict[str, dict]:
    """추적 종목 (티커 → 메타, 화면 표시 순서 유지). 저장 파일이 없거나 깨졌으면 기본 목록."""
    items = read_json(WATCHLIST_FILE, None)
    if not isinstance(items, list) or not items:
        items = DEFAULT_STOCKS
    out: dict[str, dict] = {}
    for it in items:
        try:
            t, meta = complete_stock(it)
        except Exception:
            continue
        out.setdefault(t, meta)
    return out or dict(complete_stock(it) for it in DEFAULT_STOCKS)


def save_stocks(stocks: dict[str, dict]) -> None:
    items = [{"ticker": t, "name": m["name"], "en": m.get("en", ""), "market": m["market"], "news": m["news"]}
             for t, m in stocks.items()]
    write_json(WATCHLIST_FILE, items)


def default_stocks() -> dict[str, dict]:
    return dict(complete_stock(it) for it in DEFAULT_STOCKS)


# ──────────────────────────────────────────────────────────────
# 보유 현황 (my_holdings.csv)
# ──────────────────────────────────────────────────────────────
def _empty_holdings() -> pd.DataFrame:
    return pd.DataFrame({c: pd.Series(dtype=str if c in ("티커", "종목명") else float) for c in HOLDING_COLS})


def read_holdings_file() -> pd.DataFrame:
    """CSV 전체(목록에서 뺀 종목 포함). 파일이 없으면 빈 표, 읽기 실패 시 예외."""
    if not HOLDINGS_FILE.exists():
        return _empty_holdings()
    df = pd.read_csv(HOLDINGS_FILE, dtype={"티커": str}, encoding="utf-8-sig")
    for c in HOLDING_COLS:
        if c not in df.columns:
            df[c] = "" if c == "종목명" else 0.0
    for c in NUMERIC_HOLDING_COLS:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0.0).clip(lower=0)
    df["티커"] = df["티커"].astype(str).str.strip().str.upper()
    return df[HOLDING_COLS].drop_duplicates("티커", keep="last")


def load_holdings(stocks: dict[str, dict]) -> pd.DataFrame:
    """현재 추적 종목 순서대로 보유 현황 (없는 종목은 0)."""
    base = pd.DataFrame({"티커": list(stocks), "종목명": [m["name"] for m in stocks.values()]})
    saved = read_holdings_file().drop(columns="종목명")
    merged = base.merge(saved, on="티커", how="left")
    for c in NUMERIC_HOLDING_COLS:
        merged[c] = pd.to_numeric(merged[c], errors="coerce").fillna(0.0)
    return merged[HOLDING_COLS]


def save_holdings(df: pd.DataFrame) -> None:
    """화면의 종목 행만 갱신하고, 추적 목록에서 뺀 종목의 기존 기록은 그대로 보존 (다시 추가하면 복원)."""
    try:
        old = read_holdings_file()
    except Exception:
        old = _empty_holdings()
    new = df.copy()
    for c in HOLDING_COLS:
        if c not in new.columns:
            new[c] = "" if c == "종목명" else 0.0
    keep = old[~old["티커"].isin(new["티커"])]
    out = pd.concat([new[HOLDING_COLS], keep], ignore_index=True) if not keep.empty else new[HOLDING_COLS]
    out.to_csv(HOLDINGS_FILE, index=False, encoding="utf-8-sig")
