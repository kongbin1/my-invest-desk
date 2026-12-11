"""
AI 포트폴리오 어드바이저 — Claude API + 웹 검색으로 매크로/지정학을 분석해
현재 포트폴리오 조율(현금 비중·종목 비중) 제안을 생성한다.

비용 절약 구성
- 포트폴리오 분석: 기본은 Sonnet(검색 최대 8회), 필요할 때만 Opus(검색 최대 20회)
- 요약 카드: 분석 답변 끝에 함께 작성(<brief> JSON) → 별도 호출 없음. 빠졌을 때만 Haiku로 보완
- 뉴스 브리핑: 버튼을 눌렀을 때만 Sonnet(검색 최대 2회)
- 헤드라인 번역: Haiku (번역 결과는 common.py가 파일로 영구 저장)
- 모든 호출의 실제 사용량·비용을 cache/usage_log.csv에 기록
"""
from __future__ import annotations

import csv
import json
import re
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import anthropic
import pandas as pd

MODEL_OPUS = "claude-opus-5-5"
MODEL_SONNET = "claude-sonnet-5-5"
MODEL_HAIKU = "claude-haiku-5-5"
FALLBACK_BETA = ["server-side-fallback-2026-07-01"]  # Opus/Sonnet이 거절하면 서버가 대체 모델로 이어서 답변
MAX_CONTINUATIONS = 4  # 웹 검색 중 pause_turn 발생 시 이어서 요청하는 최대 횟수

# 포트폴리오 분석 모드
ANALYSIS_MODES = {
    "eco": {"label": "절약 · Sonnet (검색 최대 8회)", "model": MODEL_SONNET, "max_searches": 8, "effort": "medium"},
    "pro": {"label": "고급 · Opus (검색 최대 20회)", "model": MODEL_OPUS, "max_searches": 20, "effort": "high"},
}
DEFAULT_MODE = "eco"
NEWS_BRIEF_SEARCHES = 2

# ──────────────────────────────────────────────────────────────
# 비용 계산 & 사용량 기록
# ──────────────────────────────────────────────────────────────
# USD / 100만 토큰: (입력, 출력, 캐시 읽기, 캐시 쓰기)
PRICES = {
    MODEL_OPUS: (4.00, 20.00, 0.20, 5.00),
    MODEL_SONNET: (2.00, 10.00, 0.10, 2.50),
    MODEL_HAIKU: (0.10, 0.50, 0.01, 0.125),
}
WEB_SEARCH_USD = 0.01  # 웹 검색 1회 ($10 / 1,000회)

F_ANALYSIS, F_BRIEF, F_NEWS, F_TRANSLATE = "포트폴리오 분석", "요약 카드 보완", "뉴스 브리핑", "헤드라인 번역"

USAGE_LOG = Path(__file__).resolve().parent / "cache" / "usage_log.csv"
USAGE_COLUMNS = ["timestamp", "feature", "model", "input_tokens", "output_tokens",
                 "cache_read_tokens", "cache_write_tokens", "web_searches", "cost_usd"]
_LOG_LOCK = threading.Lock()


def _client(api_key: str | None) -> anthropic.Anthropic:
    return anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()


def _empty_usage() -> dict:
    return {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0, "searches": 0}


def _add_usage(acc: dict, usage) -> None:
    """응답의 usage를 누적 (pause_turn으로 여러 번 요청하면 요청마다 따로 청구되므로 합산)."""
    if usage is None:
        return
    acc["input"] += getattr(usage, "input_tokens", 0) or 0
    acc["output"] += getattr(usage, "output_tokens", 0) or 0
    acc["cache_read"] += getattr(usage, "cache_read_input_tokens", 0) or 0
    acc["cache_write"] += getattr(usage, "cache_creation_input_tokens", 0) or 0
    acc["searches"] += getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0


def calc_cost(model: str, u: dict, price_model: str | None = None) -> float:
    """사용량 → USD. 대체 모델이 답한 경우 등 단가표에 없으면 요청한 모델 단가로 계산."""
    p_in, p_out, p_cr, p_cw = PRICES.get(model) or PRICES.get(price_model or "") or PRICES[MODEL_OPUS]
    return (u["input"] * p_in + u["output"] * p_out + u["cache_read"] * p_cr + u["cache_write"] * p_cw) / 1e6 \
        + u["searches"] * WEB_SEARCH_USD


def log_usage(feature: str, model: str, u: dict, price_model: str | None = None) -> float:
    """호출 1건을 usage_log.csv에 기록하고 비용(USD)을 반환."""
    cost = calc_cost(model, u, price_model)
    row = [datetime.now().strftime("%Y-%m-%d %H:%M:%S"), feature, model, u["input"], u["output"],
           u["cache_read"], u["cache_write"], u["searches"], f"{cost:.6f}"]
    try:
        with _LOG_LOCK:
            USAGE_LOG.parent.mkdir(exist_ok=True)
            is_new = not USAGE_LOG.exists()
            with USAGE_LOG.open("a", encoding="utf-8", newline="") as f:
                w = csv.writer(f)
                if is_new:
                    w.writerow(USAGE_COLUMNS)
                w.writerow(row)
    except Exception:
        pass
    return cost


def read_usage(month: str | None = None) -> list[dict]:
    """month='YYYY-MM' (기본: 이번 달), ''이면 전체 기록."""
    month = datetime.now().strftime("%Y-%m") if month is None else month
    try:
        with USAGE_LOG.open(encoding="utf-8", newline="") as f:
            return [r for r in csv.DictReader(f) if (r.get("timestamp") or "").startswith(month)]
    except Exception:
        return []


def usage_summary(month: str | None = None) -> dict:
    by: dict[str, dict] = {}
    rows = read_usage(month)
    for r in rows:
        d = by.setdefault(r.get("feature", "기타"), {"count": 0, "cost": 0.0})
        d["count"] += 1
        try:
            d["cost"] += float(r.get("cost_usd") or 0)
        except ValueError:
            pass
    return {"total": sum(d["cost"] for d in by.values()), "calls": len(rows), "by_feature": by}


def average_cost(feature: str, model: str, last: int = 10) -> float | None:
    """해당 기능·모델의 최근 호출 평균 비용(USD). 기록이 없으면 None."""
    costs = []
    for r in read_usage(""):
        if r.get("feature") == feature and r.get("model") == model:
            try:
                costs.append(float(r.get("cost_usd") or 0))
            except ValueError:
                pass
    costs = costs[-last:]
    return sum(costs) / len(costs) if costs else None


# ──────────────────────────────────────────────────────────────
# 대시보드가 yfinance로 직접 수집해 AI에 넘기는 시장 지표
# ──────────────────────────────────────────────────────────────
MACRO_TICKERS = [
    ("S&P 500", "^GSPC", ""),
    ("나스닥 종합", "^IXIC", ""),
    ("필라델피아 반도체(SOX)", "^SOX", ""),
    ("코스피", "^KS11", ""),
    ("코스닥", "^KQ11", ""),
    ("닛케이225", "^N225", ""),
    ("상해종합", "000001.SS", ""),
    ("항셍", "^HSI", ""),
    ("VIX(공포지수)", "^VIX", ""),
    ("미 국채 10년 금리(%)", "^TNX", ""),
    ("미 국채 3개월 금리(%)", "^IRX", ""),
    ("달러인덱스(DXY)", "DX-Y.NYB", ""),
    ("원/달러", "KRW=X", "USD/KRW"),
    ("엔/달러", "JPY=X", "USD/JPY"),
    ("WTI 유가($)", "CL=F", ""),
    ("금($)", "GC=F", ""),
]

# 포트폴리오 조율 방향 (공격 → 방어 순서, 요약 패널의 스펙트럼 순서와 동일)
VERDICTS = {
    "ACCUMULATE": {"label": "분할 매수", "icon": "🪜", "color": "#22C55E",
                   "desc": "조정·저점 구간. 현금을 나눠 단계적으로 투입"},
    "HOLD": {"label": "현 구성 유지", "icon": "✅", "color": "#3B82F6",
             "desc": "지금 구성이 시장 국면과 잘 맞음. 손대지 않고 유지"},
    "REBALANCE": {"label": "비중 재조정", "icon": "🔄", "color": "#A855F7",
                  "desc": "주식 총량은 그대로, 불리한 종목 → 유리한 종목으로 비중 이동"},
    "WAIT": {"label": "관망·대기", "icon": "⏸️", "color": "#F59E0B",
             "desc": "큰 이벤트(FOMC·CPI 등) 앞. 신규 매수 보류 후 결과 확인"},
    "DEFEND": {"label": "방어·현금 확대", "icon": "🛡️", "color": "#F04452",
               "desc": "위험 확대 국면. 주식 비중을 줄이고 현금 늘리기"},
}
ACTIONS = ["확대", "유지", "축소", "매수 대기", "익절", "신규 관심"]

# 요약 카드 작성 규칙 (분석 프롬프트와 Haiku 보완 프롬프트가 공유)
BRIEF_RULES = "\n".join(
    ["조율 방향(verdict)은 리포트 결론과 가장 일치하는 것을 아래에서 하나만 고르세요:"]
    + [f"- {k} ({v['label']}): {v['desc']}" for k, v in VERDICTS.items()]
    + ["",
       "작성 규칙 (모두 한국어):",
       "- headline: 결론을 담은 한 문장, 25~40자. 예) '반도체 쏠림은 그대로, 삼성전자로 나눠 담을 때'",
       "- reason: 왜 이 방향인지 핵심 근거 1~2문장, 80자 이내.",
       f"- actions: 최대 4개. action은 {' / '.join(ACTIONS)} 중 하나. 비중이 바뀌는 종목·현금을 우선. "
       "detail은 20자 이내(예: '목표 9~14%, 2회 분할').",
       "- watch: 최대 3개. '12/10 미 CPI'처럼 날짜+이벤트를 짧게.",
       "- next_review: 다음에 다시 점검할 시점, 15자 이내(예: '12/10 CPI 발표 후').",
       "- targets: 리밸런싱 계산기에 쓰는 목표 비중. 모든 보유·관심 종목과 '현금'을 하나씩, "
       "target은 종목명 그대로, weight는 총자산(현금 포함) 대비 % 숫자. 범위로 제안했다면 중간값. "
       "합계는 100이 되게 하세요. 리포트에 목표 비중이 없으면 빈 배열."]
)

SYSTEM_PROMPT = """당신은 한국 개인투자자를 돕는 매크로 전략가이자 포트폴리오 매니저입니다.
사용자의 실제 포트폴리오와 대시보드가 수집한 시장 지표를 받고, 웹 검색으로 최신 정보를 확인한 뒤
"지금 시장 상황에서 이 포트폴리오를 어떻게 조율하면 좋을지"를 한국어로 답합니다.

## 웹 검색으로 최신 상황을 확인할 것
- 미국 CPI(헤드라인·근원, 최근 발표치와 추세)와 고용 지표
- 미 연준 기준금리, 최근 FOMC 결정과 다음 회의 전망(인하/동결/인상 확률)
- 한국은행 기준금리와 최근 금통위 기조
- 일본(BOJ 금리, 엔화), 중국(경기·부양책·미중 관계)
- 세계 정세: 진행 중인 전쟁·분쟁과 휴전/종전 협상 진척, 관세·무역 이슈
- 보유 종목과 그 종목이 속한 산업의 최근 핵심 뉴스
숫자는 검색으로 확인한 값만 쓰고 발표 시점을 함께 적으세요.
확인하지 못한 내용은 추정이라고 명시하고, 수치를 지어내지 마세요.

## 판단 원칙
- 경기 사이클(회복/확장/둔화/침체)과 유동성(금리·달러) 사이클에서 현재 위치를 근거와 함께 판단하세요.
- 사용자의 투자 성향과 현금 보유액을 반영해 권장 현금 비중을 제시하세요.
- 종목별 제안은 "비중 확대 / 유지 / 축소 / 신규 관심" 중 하나로, 목표 비중 범위(%)와 이유를 붙이세요.
- 단기 가격 예측보다 분할 매수·매도, 리밸런싱 조건처럼 실행 가능한 규칙으로 제안하세요.

## 출력 형식 (반드시 지킬 것)
첫 줄은 아래 형식의 요약 한 줄만 쓰세요. 다른 텍스트를 앞에 붙이지 마세요.
SUMMARY|국면:<10자 내외>|위험도:<0~10 정수>|권장현금비중:<0~100 정수>|스탠스:<공격적/중립/방어적 중 하나>

그 다음 줄부터 마크다운으로:
### 1. 한 줄 결론
### 2. 시장 국면 진단
### 3. 매크로 체크 (표: 항목 | 최신 수치·동향 | 포트폴리오 영향)
### 4. 내 포트폴리오 진단 (집중도, 한/미 비중, 섹터 편중, 수익/손실 종목)
### 5. 조율 제안 (표: 종목 | 현재 비중 | 제안 | 목표 비중 | 이유) — 현금 행 포함
### 6. 시나리오와 체크포인트 (낙관/기본/비관 + 앞으로 2~4주 동안 볼 지표·일정)
본문 마지막 줄에는 특정 종목에 대한 매매 권유가 아닌 참고용 분석임을 한 줄로 밝히세요.
본문 분량은 읽기 편하게 2,500자 안팎으로 간결하게 쓰세요.

## 대시보드 요약 카드 (응답의 맨 끝에 한 번만)
본문을 다 쓴 뒤, 맨 끝에 아래 형식의 JSON 한 개를 <brief>와 </brief> 태그로 감싸 붙이세요.
이 JSON은 화면의 요약 카드로 따로 그려지므로 본문에서 언급하지 마세요. 태그 뒤에는 아무것도 쓰지 마세요.
<brief>{"verdict": "HOLD", "headline": "...", "reason": "...", "actions": [{"target": "현금", "action": "유지", "detail": "..."}], "watch": ["..."], "next_review": "...", "targets": [{"target": "삼성전자", "weight": 12}, {"target": "현금", "weight": 20}]}</brief>

""" + BRIEF_RULES


@dataclass
class AdvisorResult:
    text: str = ""
    summary: dict = field(default_factory=dict)
    brief: dict = field(default_factory=dict)
    sources: list[dict] = field(default_factory=list)
    searches: int = 0
    model: str = ""
    mode: str = ""
    cost_usd: float = 0.0
    created_at: str = ""
    error: str | None = None
    snapshot: dict = field(default_factory=dict)  # 분석 당시 보유 현황 (리밸런싱 비교·판정 성과 추적용)


# ──────────────────────────────────────────────────────────────
# 입력 구성 & 응답 파싱
# ──────────────────────────────────────────────────────────────
def build_user_message(
    portfolio: pd.DataFrame,
    macro: pd.DataFrame,
    cash_krw: float,
    risk_profile: str,
    usd_krw: float,
    extra_question: str,
) -> str:
    total_stock = float(portfolio["평가금액(원)"].sum())
    total_asset = total_stock + cash_krw
    cash_ratio = cash_krw / total_asset * 100 if total_asset > 0 else 0.0
    lines = [
        f"오늘 날짜: {datetime.now():%Y-%m-%d (%a) %H:%M} (한국 시간)",
        f"투자 성향: {risk_profile}",
        f"적용 환율: 1달러 = {usd_krw:,.1f}원",
        "",
        "## 내 자산 현황 (원화 기준)",
        f"- 주식 평가금액: {total_stock:,.0f}원",
        f"- 현금: {cash_krw:,.0f}원 (총자산 대비 {cash_ratio:.1f}%)",
        f"- 총자산: {total_asset:,.0f}원",
        "",
        "## 보유/관심 종목 (보유수량 0 = 관심 종목, 비중은 총자산 대비)",
        portfolio.to_markdown(index=False, floatfmt=",.2f"),
        "",
        "## 대시보드 수집 시장 지표 (yfinance, 최근 종가 기준)",
        macro.to_markdown(index=False, floatfmt=",.2f") if not macro.empty else "(수집 실패 — 웹 검색으로 확인)",
    ]
    if extra_question.strip():
        lines += ["", "## 추가 질문", extra_question.strip()]
    lines += ["", "위 정보와 웹 검색 결과를 바탕으로 지금 내 포트폴리오를 어떻게 조율하면 좋을지 분석해 주세요."]
    return "\n".join(lines)


def parse_summary(text: str) -> tuple[dict, str]:
    """첫 줄 SUMMARY|... 를 파싱하고 본문에서 제거."""
    m = re.search(r"^\s*SUMMARY\|(.+)$", text, flags=re.MULTILINE)
    if not m:
        return {}, text
    summary = {}
    for part in m.group(1).split("|"):
        if ":" in part:
            k, v = part.split(":", 1)
            summary[k.strip()] = v.strip()
    body = (text[: m.start()] + text[m.end():]).strip()
    return summary, body


def clean_brief(b) -> dict:
    """요약 카드 JSON 검증·정리. 형식이 맞지 않으면 빈 dict."""
    if not isinstance(b, dict) or b.get("verdict") not in VERDICTS or not b.get("headline"):
        return {}
    actions = [a for a in b.get("actions") or [] if isinstance(a, dict) and a.get("target") and a.get("action")]
    return {
        "verdict": b["verdict"],
        "headline": str(b["headline"]),
        "reason": str(b.get("reason", "")),
        "actions": [{"target": str(a["target"]), "action": str(a["action"]), "detail": str(a.get("detail", ""))}
                    for a in actions][:4],
        "watch": [str(w) for w in b.get("watch") or [] if w][:3],
        "next_review": str(b.get("next_review", "")),
        "targets": _clean_targets(b.get("targets")),
    }


def _clean_targets(items) -> list[dict]:
    out = []
    for t in items or []:
        try:
            w = float(t.get("weight"))
        except (TypeError, ValueError, AttributeError):
            continue
        if t.get("target") and 0 <= w <= 100:
            out.append({"target": str(t["target"]), "weight": round(w, 1)})
    return out


def parse_brief(text: str) -> tuple[dict, str]:
    """본문 끝의 <brief>{json}</brief>를 꺼내고 본문에서 제거 (닫는 태그가 잘려도 제거)."""
    m = re.search(r"<brief>(.*?)(?:</brief>|\Z)", text, flags=re.DOTALL)
    if not m:
        return {}, text
    body = (text[: m.start()] + text[m.end():]).strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", m.group(1).strip())
    try:
        return clean_brief(json.loads(raw)), body
    except Exception:
        return {}, body


def _collect_sources(content, sources: list[dict], seen: set[str]) -> None:
    """출처 수집: 동적 필터링 웹 검색은 본문 인용(citations)이 비어 있을 수 있어
    검색 결과 블록(web_search_tool_result)의 제목/URL도 함께 모은다."""
    for block in content:
        found = []
        if block.type == "text":
            found = getattr(block, "citations", None) or []
        elif block.type == "web_search_tool_result" and isinstance(block.content, list):
            found = block.content
        for item in found:
            url = getattr(item, "url", None)
            if url and url not in seen:
                seen.add(url)
                sources.append({"title": getattr(item, "title", "") or url, "url": url})


def _api_error_message(e: Exception) -> str:
    if isinstance(e, anthropic.AuthenticationError):
        return "API 키가 올바르지 않습니다. 키를 다시 확인해 주세요."
    if isinstance(e, anthropic.PermissionDeniedError):
        return "이 API 키로는 해당 모델/기능을 사용할 수 없습니다."
    if isinstance(e, anthropic.RateLimitError):
        return "요청 한도를 초과했습니다. 잠시 후 다시 시도해 주세요."
    if isinstance(e, anthropic.BadRequestError):
        msg = getattr(e, "message", str(e))
        if "credit" in msg.lower() or "balance" in msg.lower():
            return "Anthropic 계정 크레딧이 부족합니다. console.anthropic.com에서 충전해 주세요."
        return f"요청 오류: {msg}"
    if isinstance(e, anthropic.APIStatusError):
        return f"Claude API 오류 ({e.status_code}). 잠시 후 다시 시도해 주세요."
    if isinstance(e, anthropic.APIConnectionError):
        return "Claude API에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요."
    if "authentication" in str(e).lower():  # 자격 증명이 전혀 없을 때(TypeError) 등
        return "Anthropic API 키가 설정되지 않았습니다. API 키를 입력해 주세요."
    return f"AI 호출 중 오류가 발생했습니다: {e}"


# ──────────────────────────────────────────────────────────────
# 포트폴리오 분석 (스트리밍 + 웹 검색 + pause_turn 이어받기)
# ──────────────────────────────────────────────────────────────
def run_advisor(
    user_message: str,
    api_key: str | None = None,
    mode: str = DEFAULT_MODE,
    on_text: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> AdvisorResult:
    cfg = ANALYSIS_MODES.get(mode) or ANALYSIS_MODES[DEFAULT_MODE]
    result = AdvisorResult(created_at=datetime.now().strftime("%Y-%m-%d %H:%M"), model=cfg["model"], mode=mode)
    client = _client(api_key)
    messages: list = [{"role": "user", "content": user_message}]
    system = SYSTEM_PROMPT + (
        f"\n\n## 검색 한도\n웹 검색은 최대 {cfg['max_searches']}회까지만 됩니다. "
        "검색어를 묶어(예: '미국 CPI 연준 금리 전망') 한 번에 여러 지표를 확인하고, "
        "물가·금리 → 세계 정세 → 보유 종목 뉴스 순으로 우선하세요."
    )
    tools = [{
        "type": "web_search_20260318",
        "name": "web_search",
        "max_uses": cfg["max_searches"],
        "user_location": {"type": "approximate", "country": "KR", "timezone": "Asia/Seoul"},
    }]
    seen_urls: set[str] = set()
    usage = _empty_usage()

    try:
        for _ in range(MAX_CONTINUATIONS + 1):
            with client.beta.messages.stream(
                model=cfg["model"],
                max_tokens=32000,
                betas=FALLBACK_BETA,
                fallbacks="default",
                thinking={"type": "adaptive"},
                output_config={"effort": cfg["effort"]},
                system=system,
                tools=tools,
                messages=messages,
            ) as stream:
                for event in stream:
                    if event.type == "content_block_start":
                        btype = getattr(event.content_block, "type", "")
                        if btype == "server_tool_use" and getattr(event.content_block, "name", "") == "web_search":
                            result.searches += 1
                            on_status and on_status(f"🔎 웹 검색 중… ({result.searches}회)")
                        elif btype == "thinking":
                            on_status and on_status("🧠 분석 중…")
                        elif btype == "text":
                            on_status and on_status("✍️ 리포트 작성 중…")
                    elif event.type == "text":
                        result.text += event.text
                        on_text and on_text(result.text)
                final = stream.get_final_message()

            _add_usage(usage, final.usage)
            result.model = getattr(final, "model", None) or cfg["model"]
            _collect_sources(final.content, result.sources, seen_urls)

            if final.stop_reason == "pause_turn":  # 서버 도구 실행이 길어져 일시정지 → 이어서 요청
                messages.append({"role": "assistant", "content": final.content})
                continue
            if final.stop_reason == "refusal":
                result.error = "AI가 이 요청에 대한 답변을 거절했습니다. 추가 질문 내용을 바꿔 다시 시도해 주세요."
            elif final.stop_reason == "max_tokens":
                result.text += "\n\n_(분량 제한으로 리포트가 중간에 끊겼습니다.)_"
            break
    except Exception as e:
        result.error = _api_error_message(e)

    if any(usage.values()):
        result.searches = usage["searches"] or result.searches
        result.cost_usd = log_usage(F_ANALYSIS, result.model, usage, cfg["model"])

    result.summary, body = parse_summary(result.text)
    result.brief, result.text = parse_brief(body)
    return result


# ──────────────────────────────────────────────────────────────
# 요약 카드 보완 (분석 답변에 <brief>가 빠졌을 때만, Haiku)
# ──────────────────────────────────────────────────────────────
BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "verdict": {"type": "string", "enum": list(VERDICTS)},
        "headline": {"type": "string"},
        "reason": {"type": "string"},
        "actions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "target": {"type": "string"},
                    "action": {"type": "string", "enum": ACTIONS},
                    "detail": {"type": "string"},
                },
                "required": ["target", "action", "detail"],
                "additionalProperties": False,
            },
        },
        "watch": {"type": "array", "items": {"type": "string"}},
        "next_review": {"type": "string"},
        "targets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"target": {"type": "string"}, "weight": {"type": "number"}},
                "required": ["target", "weight"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["verdict", "headline", "reason", "actions", "watch", "next_review", "targets"],
    "additionalProperties": False,
}

BRIEF_SYSTEM = ("당신은 투자 리포트를 대시보드의 작은 요약 카드로 압축하는 편집자입니다.\n"
                + BRIEF_RULES + "\n리포트에 없는 내용은 만들지 마세요.")


def make_brief(report_text: str, summary: dict, api_key: str | None = None) -> tuple[dict, float]:
    """리포트 → 요약 카드 JSON (Haiku). 반환: (요약 카드 또는 빈 dict, 비용 USD)."""
    head = " / ".join(f"{k}: {v}" for k, v in summary.items())
    try:
        resp = _client(api_key).messages.create(
            model=MODEL_HAIKU,
            max_tokens=8000,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": BRIEF_SCHEMA}},
            system=BRIEF_SYSTEM,
            messages=[{"role": "user", "content": f"[요약 지표] {head}\n\n[리포트]\n{report_text}"}],
        )
    except Exception:
        return {}, 0.0
    u = _empty_usage()
    _add_usage(u, resp.usage)
    cost = log_usage(F_BRIEF, resp.model or MODEL_HAIKU, u, MODEL_HAIKU)
    if resp.stop_reason != "end_turn":
        return {}, cost
    try:
        text = next((b.text for b in resp.content if b.type == "text"), "")
        return clean_brief(json.loads(text)), cost
    except Exception:
        return {}, cost


# ──────────────────────────────────────────────────────────────
# 뉴스 센터: 전문가 시각 + 주목 뉴스 TOP 3 (버튼을 누를 때만, Sonnet + 검색 2회)
# ──────────────────────────────────────────────────────────────
STANCES = ["강세", "다소 강세", "중립", "다소 약세", "약세"]

NEWS_BRIEF_SCHEMA = {
    "type": "object",
    "properties": {
        "stance": {"type": "string", "enum": STANCES},
        "consensus": {"type": "string"},
        "target_price": {"type": "string"},
        "bull_points": {"type": "array", "items": {"type": "string"}},
        "bear_points": {"type": "array", "items": {"type": "string"}},
        "top_news": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"index": {"type": "integer"}, "why": {"type": "string"}},
                "required": ["index", "why"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["stance", "consensus", "target_price", "bull_points", "bear_points", "top_news"],
    "additionalProperties": False,
}

NEWS_BRIEF_SYSTEM = f"""당신은 한국 개인투자자를 위한 증권 뉴스 에디터입니다. 한 종목의 최신 뉴스 목록을 받고,
웹 검색으로 애널리스트·전문가 의견을 확인해 아래 두 가지를 한국어로 정리합니다.

1) 전문가 시각
- 웹 검색으로 최근 1~2개월의 애널리스트 투자의견 분포, 평균·최고·최저 목표주가, 최근 상향/하향 사례를 확인하세요.
- 웹 검색은 최대 {NEWS_BRIEF_SEARCHES}회입니다. 한 번은 한국어('OO 목표주가 컨센서스 투자의견'),
  한 번은 영어('OO stock price target analysts')처럼 검색어를 묶어서 하세요.
- stance: 전문가 전반의 방향성을 5단계 중 하나로.
- consensus: 전문가들이 보는 방향과 그 핵심 논리 2~3문장 (180자 이내).
- target_price: "평균 목표가 OO (현재가 대비 ±OO%) · 매수 OO/보유 OO/매도 OO"처럼 확인한 숫자만. 확인 못 하면 "확인 불가".
- bull_points / bear_points: 강세 근거·약세 근거 각 최대 3개, 각 40자 이내. 뉴스 목록의 내용도 근거로 활용하세요.

2) 주목 뉴스 TOP 3 (top_news)
- 주어진 뉴스 목록에서 주가·투자 판단에 가장 영향이 큰 기사 3개를 index(목록 번호)로 고르세요.
- 같은 사건을 다룬 기사는 하나만 고르고, 단순 홍보·중복 기사보다 실적·수주·투자의견·정책·업황 기사를 우선하세요.
- why: 왜 중요한지, 주가에 어떤 의미인지 60자 이내.

숫자는 검색으로 확인한 것만 쓰고, 지어내지 마세요."""


def make_news_brief(stock_name: str, ticker: str, news: list[dict], api_key: str | None = None) -> dict:
    """news: [{'title','title_ko','source','published'...}] → 전문가 시각 + TOP3. 실패 시 {'error': ..., 'cost_usd': ...}."""
    client = _client(api_key)
    listing = "\n".join(
        f"{i + 1}. {n.get('title_ko') or n['title']} ({n.get('source', '')}, "
        f"{n['published']:%m/%d %H:%M} UTC)" if n.get("published") else f"{i + 1}. {n.get('title_ko') or n['title']}"
        for i, n in enumerate(news)
    )
    messages: list = [{
        "role": "user",
        "content": f"오늘: {datetime.now():%Y-%m-%d}\n종목: {stock_name} ({ticker})\n\n[최신 뉴스 목록]\n{listing}",
    }]
    sources, seen = [], set()
    usage = _empty_usage()
    served = MODEL_SONNET
    data: dict = {}
    error = None
    try:
        for _ in range(MAX_CONTINUATIONS + 1):
            resp = client.beta.messages.create(
                model=MODEL_SONNET,
                max_tokens=16000,
                betas=FALLBACK_BETA,
                fallbacks="default",
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": NEWS_BRIEF_SCHEMA}},
                system=NEWS_BRIEF_SYSTEM,
                tools=[{"type": "web_search_20260318", "name": "web_search", "max_uses": NEWS_BRIEF_SEARCHES}],
                messages=messages,
            )
            _add_usage(usage, resp.usage)
            served = resp.model or served
            _collect_sources(resp.content, sources, seen)
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            break
        if resp.stop_reason == "refusal":
            error = "AI가 이 요청에 대한 답변을 거절했습니다."
        else:
            texts = [b.text for b in resp.content if b.type == "text"]
            data = json.loads(texts[-1]) if texts else {}
            if not data:
                error = "AI 응답이 비어 있습니다. 다시 시도해 주세요."
    except Exception as e:
        error = _api_error_message(e) if isinstance(e, anthropic.AnthropicError) else f"AI 브리핑 생성 실패: {e}"

    cost = log_usage(F_NEWS, served, usage, MODEL_SONNET) if any(usage.values()) else 0.0
    if error:
        return {"error": error, "cost_usd": cost}

    # TOP 3 인덱스 → 실제 기사로 변환해 저장 (뉴스 목록이 바뀌어도 유지되도록)
    top, used = [], set()
    for t in data.get("top_news", []):
        i = t.get("index", 0) - 1
        if 0 <= i < len(news) and i not in used:
            used.add(i)
            n = news[i]
            top.append({
                "title": n["title"], "title_ko": n.get("title_ko"), "link": n["link"], "source": n.get("source", ""),
                "published": n["published"].isoformat() if n.get("published") else None,
                "lang": n.get("lang", "ko"), "why": t.get("why", ""),
            })
    data["top_news"] = top[:3]
    data["bull_points"] = data.get("bull_points", [])[:3]
    data["bear_points"] = data.get("bear_points", [])[:3]
    data["sources"] = sources
    data["model"] = served
    data["searches"] = usage["searches"]
    data["cost_usd"] = cost
    data["created_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    return data


# ──────────────────────────────────────────────────────────────
# 뉴스 헤드라인 번역 (Haiku)
# ──────────────────────────────────────────────────────────────
def is_mostly_english(text: str) -> bool:
    hangul = len(re.findall(r"[가-힣]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return latin > 0 and hangul / (hangul + latin) < 0.2


TRANSLATE_SCHEMA = {
    "type": "object",
    "properties": {"translations": {"type": "array", "items": {"type": "string"}}},
    "required": ["translations"],
    "additionalProperties": False,
}


def translate_headlines(titles: list[str], api_key: str | None = None) -> list[str]:
    """영문 헤드라인 목록을 한국어로 번역. 실패 시 빈 리스트."""
    if not titles:
        return []
    numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(titles))
    try:
        resp = _client(api_key).messages.create(
            model=MODEL_HAIKU,
            max_tokens=8000,
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": TRANSLATE_SCHEMA}},
            system=(
                "영문 금융 뉴스 헤드라인을 한국 경제신문 제목 스타일의 자연스러운 한국어로 번역하세요. "
                "회사명은 한국에서 통용되는 표기(엔비디아, 팔란티어, GE버노바, 로켓랩, 모건스탠리 등)를 쓰고, "
                "티커·숫자·인용구 의미는 그대로 유지하세요. 입력과 같은 순서·같은 개수로 translations 배열에 담으세요."
            ),
            messages=[{"role": "user", "content": numbered}],
        )
    except Exception:
        return []
    u = _empty_usage()
    _add_usage(u, resp.usage)
    log_usage(F_TRANSLATE, resp.model or MODEL_HAIKU, u, MODEL_HAIKU)
    if resp.stop_reason != "end_turn":
        return []
    try:
        text = next((b.text for b in resp.content if b.type == "text"), "")
        out = json.loads(text).get("translations", [])
    except Exception:
        return []
    return out if len(out) == len(titles) else []


# ──────────────────────────────────────────────────────────────
# 리포트 저장/불러오기
# ──────────────────────────────────────────────────────────────
def save_report(result: AdvisorResult, folder: Path) -> Path:
    folder.mkdir(exist_ok=True)
    path = folder / f"report_{datetime.now():%Y%m%d_%H%M%S}.json"
    update_report(path, result)
    return path


def update_report(path: Path, result: AdvisorResult) -> None:
    path.write_text(json.dumps(result.__dict__, ensure_ascii=False, indent=2), encoding="utf-8")


def list_reports(folder: Path) -> list[Path]:
    if not folder.exists():
        return []
    return sorted(folder.glob("report_*.json"), reverse=True)


def load_report(path: Path) -> AdvisorResult | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return AdvisorResult(**{k: v for k, v in data.items() if k in AdvisorResult.__dataclass_fields__})
    except Exception:
        return None
