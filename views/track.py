"""
📈 판정 성과 — 저장된 AI 리포트마다 그 뒤 보유 종목·시장이 실제로 어떻게 움직였는지, 판정과 행동 제안이 맞았는지
"""
from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ai_advisor  # noqa: E402
import store  # noqa: E402
import track  # noqa: E402
from common import DOWN, FLAT, UP, fetch_history, get_stocks, inject_css, render_usage_sidebar, sidebar_nav  # noqa: E402

st.set_page_config(page_title="판정 성과 · My Invest Desk", page_icon="📈", layout="wide")
inject_css()
sidebar_nav()

STOCKS = get_stocks()
EVAL_LABEL = {"hit": "✅ 적중", "miss": "❌ 빗나감", "flat": "➖ 보합"}


def fp(v: float | None, digits: int = 2) -> str:
    return "–" if v is None or pd.isna(v) else f"{v:+.{digits}f}%"


def color_of(v: float | None) -> str:
    return FLAT if not v else (UP if v > 0 else DOWN)


def card(label: str, value: str, delta: str = "", value_color: str = "") -> str:
    d = f'<div class="delta" style="color:{FLAT}">{delta}</div>' if delta else ""
    vs = f' style="color:{value_color}"' if value_color else ""
    return f'<div class="card"><div class="label">{label}</div><div class="value"{vs}>{value}</div>{d}</div>'


def verdict_name(v: str) -> str:
    meta = ai_advisor.VERDICTS.get(v)
    return f"{meta['icon']} {meta['label']}" if meta else (v or "–")


def verdict_eval_text(e: dict) -> str:
    if not e["has_data"]:
        return "⏳ 거래일 대기"
    if not track.VERDICT_DIR.get(e["verdict"], 0):
        return "– 방향 판정 아님"
    return EVAL_LABEL.get(e["verdict_eval"], "–")


def action_tally(e: dict) -> str:
    judged = [a["eval"] for a in e["actions"] if a["eval"] in ("hit", "miss")]
    return f"{sum(x == 'hit' for x in judged)}/{len(judged)}" if judged else "–"


def color_returns(df: pd.DataFrame, cols: list[str], raw: pd.DataFrame) -> pd.DataFrame:
    """문자열로 만든 표에 원래 숫자(raw)의 부호로 색을 입힌다."""
    css = pd.DataFrame("", index=df.index, columns=df.columns)
    for c in cols:
        for i in df.index:
            v = raw.at[i, c]
            if v is not None and not pd.isna(v) and v != 0:
                css.at[i, c] = f"color: {UP if v > 0 else DOWN}; font-weight: 600;"
    return css


def eval_style(df: pd.DataFrame, col: str) -> pd.DataFrame:
    css = pd.DataFrame("", index=df.index, columns=df.columns)
    for i in df.index:
        s = str(df.at[i, col])
        if s.startswith("✅"):
            css.at[i, col] = "color: #22C55E; font-weight: 700;"
        elif s.startswith("❌"):
            css.at[i, col] = f"color: {UP}; font-weight: 700;"
    return css


# ──────────────────────────────────────────────────────────────
st.markdown("<div class='section-title'>📈 AI 판정 성과</div>", unsafe_allow_html=True)
st.caption("저장된 AI 리포트마다, 그 뒤 보유 종목과 시장이 실제로 어떻게 움직였는지 보고 판정·행동 제안이 맞았는지 채점합니다. "
           "새 분석을 할 때마다 자동으로 쌓입니다.")

reports = ai_advisor.list_reports(store.REPORTS_DIR)
if not reports:
    st.info("아직 저장된 AI 리포트가 없습니다. 대시보드에서 AI 분석을 실행하면 여기서 성과를 추적합니다.")
    st.stop()

holdings = store.load_holdings(STOCKS)
current_qty = {t: float(q or 0) for t, q in zip(holdings["티커"], holdings["보유수량"])}

with st.spinner("리포트 이후 시세를 불러오는 중…"):
    evals = []
    for p in reports:
        res = ai_advisor.load_report(p)
        e = track.evaluate(res, STOCKS, current_qty, fetch_history) if res else None
        if e:
            evals.append(e)

if not evals:
    st.warning("리포트를 읽지 못했습니다.")
    st.stop()

# ── 요약 카드 ─────────────────────────────────────────────────
sc = track.scorecard(evals)
latest = evals[0]
k1, k2, k3, k4 = st.columns(4)
k1.markdown(card("평가한 리포트", f"{sc['reports']}개",
                 f"최근 {latest['created_at'][:10]} · {latest['elapsed_days']}일 경과"), unsafe_allow_html=True)
k2.markdown(card("판정 적중", f"{sc['verdict_hit']}/{sc['verdict_n']}" if sc["verdict_n"] else "–",
                 "분할 매수·관망·방어만 채점"), unsafe_allow_html=True)
k3.markdown(card("행동 제안 적중", f"{sc['action_hit']}/{sc['action_n']}" if sc["action_n"] else "–",
                 "확대·축소·익절·매수 대기 등"), unsafe_allow_html=True)
k4.markdown(card("최근 리포트 이후 보유 종목", fp(latest["portfolio_ret"]),
                 " · ".join(f"{k} {fp(v)}" for k, v in latest["bench"].items()),
                 color_of(latest["portfolio_ret"])), unsafe_allow_html=True)
if sc["verdict_n"] + sc["action_n"] < 5:
    st.caption("⚠️ 채점된 건수가 아직 적어서 적중률은 참고만 하세요. 리포트가 쌓일수록 의미가 생깁니다.")

# ── 리포트별 결과 ─────────────────────────────────────────────
st.markdown("<div class='section-title'>리포트별 결과</div>", unsafe_allow_html=True)
raw = pd.DataFrame({
    "보유 종목": [e["portfolio_ret"] for e in evals],
    **{k: [e["bench"].get(k) for e in evals] for k in evals[0]["bench"]},
})
table = pd.DataFrame({
    "리포트": [e["created_at"] for e in evals],
    "판정": [verdict_name(e["verdict"]) for e in evals],
    "경과": [f"{e['elapsed_days']}일" for e in evals],
    "보유 종목": [fp(v) for v in raw["보유 종목"]],
    **{k: [fp(v) for v in raw[k]] for k in evals[0]["bench"]},
    "판정 평가": [verdict_eval_text(e) for e in evals],
    "행동 적중": [action_tally(e) for e in evals],
    "기준": ["추정" if e["estimated"] else "저장된 보유 현황" for e in evals],
})
ret_cols = ["보유 종목", *evals[0]["bench"]]
st.dataframe(
    table.style.apply(lambda d: color_returns(d, ret_cols, raw), axis=None)
               .apply(lambda d: eval_style(d, "판정 평가"), axis=None),
    hide_index=True, width="stretch",
    column_config={c: st.column_config.TextColumn(c, alignment="right") for c in [*ret_cols, "경과", "행동 적중"]},
)
if any(e["estimated"] for e in evals):
    st.caption("'추정': 보유 현황을 저장하기 전의 리포트라 지금 보유 수량과 리포트 시각의 종가로 계산했습니다.")

# ── 리포트 상세 ───────────────────────────────────────────────
st.markdown("<div class='section-title'>리포트 상세</div>", unsafe_allow_html=True)
idx = st.selectbox("리포트 선택", range(len(evals)),
                   format_func=lambda i: f"{evals[i]['created_at']} · {verdict_name(evals[i]['verdict'])}")
e = evals[idx]
if e["headline"]:
    st.markdown(f"**{verdict_name(e['verdict'])}** — {e['headline']}")
if not e["has_data"]:
    st.info("리포트 이후 아직 거래일이 없어 평가할 수 없습니다. 다음 장 마감 뒤에 다시 확인하세요.")

left, right = st.columns([1.25, 1], gap="medium")
with left:
    st.markdown("**행동 제안 채점**")
    if e["actions"]:
        acts = pd.DataFrame(e["actions"])
        araw = acts[["ret", "excess"]].rename(columns={"ret": "이후 등락", "excess": "시장 대비"})
        aview = pd.DataFrame({
            "대상": acts["target"], "제안": acts["action"], "내용": acts["detail"],
            "이후 등락": [fp(v) for v in acts["ret"]], "시장 대비": [fp(v) for v in acts["excess"]],
            "평가": [EVAL_LABEL.get(v, "–") if v else ("– 유지" if a == "유지" else "–")
                   for v, a in zip(acts["eval"], acts["action"])],
            "비고": acts["note"],
        })
        st.dataframe(
            aview.style.apply(lambda d: color_returns(d, ["이후 등락", "시장 대비"], araw), axis=None)
                       .apply(lambda d: eval_style(d, "평가"), axis=None),
            hide_index=True, width="stretch",
            column_config={"내용": st.column_config.TextColumn("내용", width="medium"),
                           **{c: st.column_config.TextColumn(c, alignment="right") for c in ["이후 등락", "시장 대비"]}},
        )
    else:
        st.caption("이 리포트에는 행동 제안이 없습니다.")

with right:
    st.markdown("**종목별 리포트 이후 등락** (현지 통화)")
    rows = pd.DataFrame(e["stocks"])
    if not rows.empty:
        rows = rows.sort_values("ret", ascending=False, na_position="last").reset_index(drop=True)
        sraw = rows[["ret", "excess"]].rename(columns={"ret": "등락", "excess": "시장 대비"})

        def price(v, m):
            return "–" if v is None or pd.isna(v) else (f"₩{v:,.0f}" if m == "KR" else f"${v:,.2f}")

        sview = pd.DataFrame({
            "종목": rows["name"],
            "당시": [price(v, m) for v, m in zip(rows["p0"], rows["market"])],
            "현재": [price(v, m) for v, m in zip(rows["p1"], rows["market"])],
            "등락": [fp(v) for v in rows["ret"]],
            "시장 대비": [fp(v) for v in rows["excess"]],
            "보유": ["✔" if q > 0 else "" for q in rows["qty"]],
        })
        st.dataframe(
            sview.style.apply(lambda d: color_returns(d, ["등락", "시장 대비"], sraw), axis=None),
            hide_index=True, width="stretch",
            column_config={c: st.column_config.TextColumn(c, alignment="right") for c in ["당시", "현재", "등락", "시장 대비"]},
        )
    st.caption("시장 대비 = 그 종목 등락 − 같은 시장 지수(한국 코스피, 미국 나스닥) 등락")

with st.expander("채점 기준"):
    st.markdown(f"""
- **기준 가격**: 분석할 때 저장한 보유 현황의 가격. 예전 리포트는 리포트 시각에 이미 나와 있던 마지막 종가
  (한국 15:30, 미국 뉴욕 16:00 마감 기준)로 추정합니다.
- **판정**: 🪜 분할 매수는 그 뒤 *보유 종목 전체(원화 환산)*가 오르면 적중, ⏸️ 관망·🛡️ 방어는 내리면 적중입니다.
  ✅ 현 구성 유지·🔄 비중 재조정은 방향을 맞히는 판정이 아니라서 행동 제안으로만 채점합니다.
- **행동 제안**: 확대·신규 관심은 그 종목이 오르면 적중, 축소·익절은 내리면 적중,
  매수 대기(지금 말고 더 싸게 사자)는 내리면 적중입니다. 현금 확대는 보유 종목 전체가 내리면 적중입니다. 유지는 채점하지 않습니다.
- 움직임이 ±{track.BAND:g}% 안이면 '보합'으로 보고 적중률 계산에서 뺍니다.
- 기간은 리포트부터 지금까지입니다. 짧은 기간의 등락은 운이 크게 작용하니 여러 리포트를 모아 보세요.
""")

render_usage_sidebar()
