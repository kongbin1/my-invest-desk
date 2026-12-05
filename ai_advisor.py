"""
AI 포트폴리오 어드바이저 — Claude API + 웹 검색으로 매크로/지정학을 분석해
현재 포트폴리오 조율(현금 비중·종목 비중) 제안을 생성한다.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable

import anthropic
import pandas as pd

MODEL = "claude-opus-5-5"
MAX_CONTINUATIONS = 4  # 웹 검색 중 pause_turn 발생 시 이어서 요청하는 최대 횟수

# 대시보드가 yfinance로 직접 수집해 AI에 넘기는 시장 지표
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

SYSTEM_PROMPT = """당신은 한국 개인투자자를 돕는 매크로 전략가이자 포트폴리오 매니저입니다.
사용자의 실제 포트폴리오와 대시보드가 수집한 시장 지표를 받고, 웹 검색으로 최신 정보를 확인한 뒤
"지금 시장 상황에서 이 포트폴리오를 어떻게 조율하면 좋을지"를 한국어로 답합니다.

## 반드시 웹 검색으로 최신 상황을 확인할 것
- 미국 CPI(헤드라인·근원, 최근 발표치와 추세)와 고용 지표
- 미 연준 기준금리, 최근 FOMC 결정과 다음 회의 전망(인하/동결/인상 확률)
- 한국은행 기준금리와 최근 금통위 기조
- 일본(BOJ 금리, 엔화), 중국(경기·부양책·미중 관계)
- 세계 정세: 진행 중인 전쟁·분쟁과 휴전/종전 협상 진척, 관세·무역 이슈
- 보유 종목과 관련 산업(반도체·HBM·AI 인프라·전력·우주항공)의 최근 핵심 뉴스
검색은 꼭 필요한 만큼만 하되, 숫자는 검색으로 확인한 값만 쓰고 발표 시점을 함께 적으세요.
확인하지 못한 내용은 추정이라고 명시하고, 수치를 지어내지 마세요.

## 판단 원칙
- 경기 사이클(회복/확장/둔화/침체)과 유동성(금리·달러) 사이클에서 현재 위치를 근거와 함께 판단하세요.
- 사용자의 투자 성향과 현금 보유액을 반영해 권장 현금 비중을 제시하세요.
- 종목별 제안은 "비중 확대 / 유지 / 축소 / 신규 관심" 중 하나로, 목표 비중 범위(%)와 이유를 붙이세요.
- 단기 가격 예측보다 분할 매수·매도, 리밸런싱 조건처럼 실행 가능한 규칙으로 제안하세요.
- 특정 종목에 대한 매매 권유가 아니라 참고용 분석임을 마지막에 한 줄로 밝히세요.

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
전체 분량은 읽기 편하게 2,500자 안팎으로 간결하게 쓰세요."""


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


@dataclass
class AdvisorResult:
    text: str = ""
    summary: dict = field(default_factory=dict)
    brief: dict = field(default_factory=dict)
    sources: list[dict] = field(default_factory=list)
    searches: int = 0
    model: str = MODEL
    created_at: str = ""
    error: str | None = None


# ──────────────────────────────────────────────────────────────
# 입력 구성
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


# ──────────────────────────────────────────────────────────────
# Claude 호출 (스트리밍 + 웹 검색 + pause_turn 이어받기)
# ──────────────────────────────────────────────────────────────
def run_advisor(
    user_message: str,
    api_key: str | None = None,
    effort: str = "high",
    on_text: Callable[[str], None] | None = None,
    on_status: Callable[[str], None] | None = None,
) -> AdvisorResult:
    result = AdvisorResult(created_at=datetime.now().strftime("%Y-%m-%d %H:%M"))
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    messages: list = [{"role": "user", "content": user_message}]
    tools = [{
        "type": "web_search_20260318",
        "name": "web_search",
        "max_uses": 20,
        "user_location": {"type": "approximate", "country": "KR", "timezone": "Asia/Seoul"},
    }]
    seen_urls: set[str] = set()

    try:
        for _ in range(MAX_CONTINUATIONS + 1):
            with client.beta.messages.stream(
                model=MODEL,
                max_tokens=32000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                thinking={"type": "adaptive"},
                output_config={"effort": effort},
                system=SYSTEM_PROMPT,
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

            result.model = getattr(final, "model", MODEL) or MODEL
            # 출처 수집: 동적 필터링 웹 검색은 본문 인용(citations)이 비어 있을 수 있어
            # 검색 결과 블록(web_search_tool_result)의 제목/URL도 함께 모은다.
            for block in final.content:
                found = []
                if block.type == "text":
                    found = getattr(block, "citations", None) or []
                elif block.type == "web_search_tool_result" and isinstance(block.content, list):
                    found = block.content
                for item in found:
                    url = getattr(item, "url", None)
                    if url and url not in seen_urls:
                        seen_urls.add(url)
                        result.sources.append({"title": getattr(item, "title", "") or url, "url": url})

            if final.stop_reason == "pause_turn":  # 서버 도구 실행이 길어져 일시정지 → 이어서 요청
                messages.append({"role": "assistant", "content": final.content})
                continue
            if final.stop_reason == "refusal":
                result.error = "AI가 이 요청에 대한 답변을 거절했습니다. 추가 질문 내용을 바꿔 다시 시도해 주세요."
            elif final.stop_reason == "max_tokens":
                result.text += "\n\n_(분량 제한으로 리포트가 중간에 끊겼습니다.)_"
            break
    except anthropic.AuthenticationError:
        result.error = "API 키가 올바르지 않습니다. 키를 다시 확인해 주세요."
    except anthropic.PermissionDeniedError:
        result.error = "이 API 키로는 해당 모델/기능을 사용할 수 없습니다."
    except anthropic.RateLimitError:
        result.error = "요청 한도를 초과했습니다. 잠시 후 다시 시도해 주세요."
    except anthropic.BadRequestError as e:
        msg = getattr(e, "message", str(e))
        if "credit" in msg.lower() or "balance" in msg.lower():
            result.error = "Anthropic 계정 크레딧이 부족합니다. console.anthropic.com에서 충전해 주세요."
        else:
            result.error = f"요청 오류: {msg}"
    except anthropic.APIStatusError as e:
        result.error = f"Claude API 오류 ({e.status_code}). 잠시 후 다시 시도해 주세요."
    except anthropic.APIConnectionError:
        result.error = "Claude API에 연결하지 못했습니다. 인터넷 연결을 확인해 주세요."
    except anthropic.AnthropicError as e:
        result.error = f"Claude API 호출 실패: {e}"
    except Exception as e:  # 자격 증명이 전혀 없을 때(TypeError) 등
        if "authentication" in str(e).lower():
            result.error = "Anthropic API 키가 설정되지 않았습니다. API 키를 입력해 주세요."
        else:
            result.error = f"AI 분석 중 오류가 발생했습니다: {e}"

    result.summary, result.text = parse_summary(result.text)
    return result


# ──────────────────────────────────────────────────────────────
# 리포트 → 대시보드 요약 카드 (구조화 출력)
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
    },
    "required": ["verdict", "headline", "reason", "actions", "watch", "next_review"],
    "additionalProperties": False,
}

BRIEF_SYSTEM = "\n".join(
    ["당신은 투자 리포트를 대시보드의 작은 요약 카드로 압축하는 편집자입니다.",
     "리포트의 결론과 가장 일치하는 조율 방향(verdict)을 아래에서 하나만 고르세요:"]
    + [f"- {k} ({v['label']}): {v['desc']}" for k, v in VERDICTS.items()]
    + ["",
       "작성 규칙 (모두 한국어):",
       "- headline: 결론을 담은 한 문장, 25~40자. 예) '반도체 쏠림은 그대로, 삼성전자로 나눠 담을 때'",
       "- reason: 왜 이 방향인지 핵심 근거 1~2문장, 80자 이내.",
       "- actions: 최대 4개. 비중이 바뀌는 종목·현금을 우선. detail은 20자 이내(예: '목표 9~14%, 2회 분할').",
       "- watch: 최대 3개. '12/10 미 CPI'처럼 날짜+이벤트를 짧게.",
       "- next_review: 다음에 다시 점검할 시점, 15자 이내(예: '12/10 CPI 발표 후').",
       "리포트에 없는 내용은 만들지 마세요."]
)


def make_brief(report_text: str, summary: dict, api_key: str | None = None) -> dict:
    """저장된 리포트를 요약 카드용 JSON으로 압축. 실패 시 빈 dict."""
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    head = " / ".join(f"{k}: {v}" for k, v in summary.items())
    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=4000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={"effort": "low", "format": {"type": "json_schema", "schema": BRIEF_SCHEMA}},
            system=BRIEF_SYSTEM,
            messages=[{"role": "user", "content": f"[요약 지표] {head}\n\n[리포트]\n{report_text}"}],
        )
        if resp.stop_reason != "end_turn":
            return {}
        text = next((b.text for b in resp.content if b.type == "text"), "")
        brief = json.loads(text)
        brief["actions"] = brief.get("actions", [])[:4]
        brief["watch"] = brief.get("watch", [])[:3]
        return brief if brief.get("verdict") in VERDICTS else {}
    except Exception:
        return {}


# ──────────────────────────────────────────────────────────────
# 뉴스 센터: 전문가 시각 + 주목 뉴스 TOP 3 (웹 검색 + 구조화 출력)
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

NEWS_BRIEF_SYSTEM = """당신은 한국 개인투자자를 위한 증권 뉴스 에디터입니다. 한 종목의 최신 뉴스 목록을 받고,
웹 검색으로 애널리스트·전문가 의견을 확인해 아래 두 가지를 한국어로 정리합니다.

1) 전문가 시각
- 웹 검색으로 최근 1~2개월의 애널리스트 투자의견 분포, 평균·최고·최저 목표주가, 최근 상향/하향 사례를 확인하세요.
  (예: "OO 애널리스트 컨센서스", "OO 목표주가", "OO price target analyst")
- stance: 전문가 전반의 방향성을 5단계 중 하나로.
- consensus: 전문가들이 보는 방향과 그 핵심 논리 2~3문장 (180자 이내).
- target_price: "평균 목표가 OO (현재가 대비 ±OO%) · 매수 OO/보유 OO/매도 OO"처럼 확인한 숫자만. 확인 못 하면 "확인 불가".
- bull_points / bear_points: 강세 근거·약세 근거 각 최대 3개, 각 40자 이내.

2) 주목 뉴스 TOP 3 (top_news)
- 주어진 뉴스 목록에서 주가·투자 판단에 가장 영향이 큰 기사 3개를 index(목록 번호)로 고르세요.
- 같은 사건을 다룬 기사는 하나만 고르고, 단순 홍보·중복 기사보다 실적·수주·투자의견·정책·업황 기사를 우선하세요.
- why: 왜 중요한지, 주가에 어떤 의미인지 60자 이내.

숫자는 검색으로 확인한 것만 쓰고, 지어내지 마세요. 웹 검색은 꼭 필요한 만큼만(최대 5회) 하세요."""


def make_news_brief(stock_name: str, ticker: str, news: list[dict], api_key: str | None = None) -> dict:
    """news: [{'title','title_ko','source','published'...}] → 전문가 시각 + TOP3. 실패 시 {'error': ...}."""
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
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
    try:
        for _ in range(MAX_CONTINUATIONS + 1):
            resp = client.beta.messages.create(
                model=MODEL,
                max_tokens=16000,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"effort": "medium", "format": {"type": "json_schema", "schema": NEWS_BRIEF_SCHEMA}},
                system=NEWS_BRIEF_SYSTEM,
                tools=[{"type": "web_search_20260318", "name": "web_search", "max_uses": 5}],
                messages=messages,
            )
            for block in resp.content:
                if block.type == "web_search_tool_result" and isinstance(block.content, list):
                    for it in block.content:
                        url = getattr(it, "url", None)
                        if url and url not in seen:
                            seen.add(url)
                            sources.append({"title": getattr(it, "title", "") or url, "url": url})
            if resp.stop_reason == "pause_turn":
                messages.append({"role": "assistant", "content": resp.content})
                continue
            break
        if resp.stop_reason == "refusal":
            return {"error": "AI가 이 요청에 대한 답변을 거절했습니다."}
        texts = [b.text for b in resp.content if b.type == "text"]
        data = json.loads(texts[-1]) if texts else {}
    except anthropic.AuthenticationError:
        return {"error": "API 키가 올바르지 않습니다."}
    except anthropic.RateLimitError:
        return {"error": "요청 한도를 초과했습니다. 잠시 후 다시 시도해 주세요."}
    except anthropic.APIStatusError as e:
        return {"error": f"Claude API 오류 ({e.status_code})"}
    except anthropic.APIConnectionError:
        return {"error": "Claude API에 연결하지 못했습니다."}
    except Exception as e:
        return {"error": f"AI 브리핑 생성 실패: {e}"}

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
    data["created_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    return data


# ──────────────────────────────────────────────────────────────
# 뉴스 헤드라인 번역
# ──────────────────────────────────────────────────────────────
def is_mostly_english(text: str) -> bool:
    hangul = len(re.findall(r"[가-힣]", text))
    latin = len(re.findall(r"[A-Za-z]", text))
    return latin > 0 and hangul / (hangul + latin) < 0.2


def translate_headlines(titles: list[str], api_key: str | None = None) -> list[str]:
    """영문 헤드라인 목록을 한국어로 번역. 실패 시 빈 리스트."""
    if not titles:
        return []
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    numbered = "\n".join(f"{i + 1}. {t}" for i, t in enumerate(titles))
    try:
        resp = client.beta.messages.create(
            model=MODEL,
            max_tokens=4000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            output_config={
                "effort": "low",
                "format": {
                    "type": "json_schema",
                    "schema": {
                        "type": "object",
                        "properties": {"translations": {"type": "array", "items": {"type": "string"}}},
                        "required": ["translations"],
                        "additionalProperties": False,
                    },
                },
            },
            system=(
                "영문 금융 뉴스 헤드라인을 한국 경제신문 제목 스타일의 자연스러운 한국어로 번역하세요. "
                "회사명은 한국에서 통용되는 표기(엔비디아, 팔란티어, GE버노바, 로켓랩, 모건스탠리 등)를 쓰고, "
                "티커·숫자·인용구 의미는 그대로 유지하세요. 입력과 같은 순서·같은 개수로 translations 배열에 담으세요."
            ),
            messages=[{"role": "user", "content": numbered}],
        )
        if resp.stop_reason == "refusal":
            return []
        text = next((b.text for b in resp.content if b.type == "text"), "")
        out = json.loads(text).get("translations", [])
        return out if len(out) == len(titles) else []
    except Exception:
        return []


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
