"""
🔔 알림 — 텔레그램/디스코드 채널 설정, 알림 규칙, 경제 일정, 미리보기·전송, 자동 실행 안내
"""
from __future__ import annotations

import sys
from datetime import date, datetime
from pathlib import Path

import pandas as pd
import streamlit as st

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import alerts  # noqa: E402
from common import fetch_history, fetch_valuation, get_stocks, inject_css, render_usage_sidebar, sidebar_nav  # noqa: E402

st.set_page_config(page_title="알림 · My Invest Desk", page_icon="🔔", layout="wide")
inject_css()
sidebar_nav()

STOCKS = get_stocks()
cfg = alerts.load_config()
now = datetime.now(alerts.KST)

if msg := st.session_state.pop("alerts_toast", None):
    st.toast(msg, icon="✅")

st.markdown("<div class='section-title'>🔔 알림</div>", unsafe_allow_html=True)
st.caption("🟢 매수 관심 구간 진입, 하루 급등락, FOMC·CPI 같은 일정을 텔레그램이나 디스코드로 받습니다. "
           "새로 생긴 알림만 한 메시지로 묶어 보내고, 같은 알림은 다시 보내지 않습니다.")

# ── 채널 ──────────────────────────────────────────────────────
st.markdown("<div class='section-title'>알림 받을 곳</div>", unsafe_allow_html=True)
c_tg, c_dc = st.columns(2, gap="large")
with c_tg:
    tg_on = st.toggle("텔레그램", value=bool(cfg["telegram"]["enabled"]))
    tg_token = st.text_input("봇 토큰", value=cfg["telegram"]["token"], type="password",
                             placeholder="123456789:ABC...", disabled=not tg_on)
    tg_chat = st.text_input("chat ID", value=str(cfg["telegram"]["chat_id"]), placeholder="예: 123456789",
                            disabled=not tg_on)
    if tg_on and st.button("chat ID 찾기", help="봇에게 아무 메시지나 먼저 보낸 뒤 누르세요"):
        chats, err = alerts.telegram_chats(tg_token)
        if err:
            st.error(err)
        elif not chats:
            st.warning("봇이 받은 메시지가 없습니다. 텔레그램에서 봇에게 아무 메시지나 보낸 뒤 다시 누르세요.")
        else:
            st.info("찾은 채팅: " + ", ".join(f"{c['name'] or '(이름 없음)'} → `{c['id']}`" for c in chats))
    with st.expander("텔레그램 봇 만드는 법"):
        st.markdown("1. 텔레그램에서 **@BotFather** 검색 → `/newbot` → 이름 정하기 → **봇 토큰**을 복사해 위에 붙여넣기\n"
                    "2. 만든 봇과 대화를 열고 아무 메시지나 보내기\n"
                    "3. **chat ID 찾기**를 눌러 나온 숫자를 chat ID에 넣기")
with c_dc:
    dc_on = st.toggle("디스코드", value=bool(cfg["discord"]["enabled"]))
    dc_hook = st.text_input("웹훅 주소", value=cfg["discord"]["webhook"], type="password",
                            placeholder="https://discord.com/api/webhooks/...", disabled=not dc_on)
    if dc_on and dc_hook and not alerts.is_discord_webhook(dc_hook):
        st.warning("디스코드 웹훅 주소 형식(https://discord.com/api/webhooks/...)이 아닙니다.")
    with st.expander("디스코드 웹훅 만드는 법"):
        st.markdown("서버 설정 → **연동** → **웹후크** → 새 웹후크 → 알림 받을 채널 선택 → **웹후크 URL 복사** → 위에 붙여넣기")
st.caption("🔒 봇 토큰과 웹훅 주소는 이 PC의 my_alerts.json에만 저장되고 git에는 올라가지 않습니다. "
           "이 값을 아는 사람은 누구나 그 채널에 메시지를 보낼 수 있으니 공유하지 마세요.")

# ── 규칙 ──────────────────────────────────────────────────────
st.markdown("<div class='section-title'>알림 규칙</div>", unsafe_allow_html=True)
rules = cfg["rules"]
r1, r2, r3 = st.columns(3, gap="large")
with r1:
    sig_on = st.checkbox("🟢 매수 관심 구간 진입", value=bool(rules["signal"]),
                         help="52주 고점 대비 -20% 이하 또는 PER(선행PER) 5배 이하 — 대시보드의 🟢 표시와 같은 기준")
    sig_cd = st.number_input("관심 구간에 머무는 동안 다시 알릴 간격(일)", 1, 60, int(rules["signal_cooldown_days"]),
                             disabled=not sig_on)
with r2:
    mv_on = st.checkbox("⚡ 하루 급등락", value=bool(rules["move"]))
    mv_pct = st.number_input("기준 등락률 (±%)", 1.0, 30.0, float(rules["move_pct"]), step=0.5, disabled=not mv_on)
with r3:
    ev_on = st.checkbox("📅 경제 일정", value=bool(rules["events"]))
    ev_before = st.number_input("며칠 전부터 알릴까요 (당일은 항상)", 0, 7, int(rules["event_days_before"]),
                                disabled=not ev_on)

# ── 경제 일정 ─────────────────────────────────────────────────
st.markdown("<div class='section-title'>경제 일정</div>", unsafe_allow_html=True)
left, right = st.columns([1.3, 1], gap="large")
with left:
    ev_df = pd.DataFrame(cfg["events"] or [], columns=["date", "time", "title"])
    ev_df["date"] = pd.to_datetime(ev_df["date"], errors="coerce").dt.date
    edited = st.data_editor(
        ev_df, num_rows="dynamic", hide_index=True, width="stretch", height=300, key="events_editor",
        column_config={
            "date": st.column_config.DateColumn("날짜 (미국 동부)", format="YYYY-MM-DD", required=True),
            "time": st.column_config.TextColumn("시각 (미국 동부)", help="HH:MM, 예: 08:30", required=True),
            "title": st.column_config.TextColumn("일정", required=True),
        },
    )
    st.caption("기본값: FOMC 금리 결정(둘째 날 14:00)과 미국 CPI(08:30) — federalreserve.gov·bls.gov 공개 일정. "
               "일정은 바뀔 수 있으니 필요하면 고치거나 줄을 추가하세요. 한국 시간은 서머타임까지 자동 계산합니다.")
with right:
    st.markdown("**다가오는 일정 (한국 시간)**")
    up = alerts.upcoming_events(cfg["events"], now, limit=6)
    if up:
        st.dataframe(pd.DataFrame({"한국 시간": [f"{t:%Y-%m-%d} ({'월화수목금토일'[t.weekday()]}) {t:%H:%M}" for t, _ in up],
                                   "일정": [e["title"] for _, e in up],
                                   "남은 날": [f"D-{(t.date() - now.date()).days}" if t.date() > now.date() else "오늘"
                                             for t, _ in up]}),
                     hide_index=True, width="stretch")
    else:
        st.caption("다가오는 일정이 없습니다.")


def collect() -> dict:
    events = []
    for _, r in edited.iterrows():
        d, tm, title = r.get("date"), str(r.get("time") or "").strip(), str(r.get("title") or "").strip()
        if pd.isna(d) or not title:
            continue
        d = d.isoformat() if isinstance(d, (date, datetime)) else str(d)[:10]
        events.append({"date": d, "time": tm or "00:00", "title": title})
    return {
        "telegram": {"enabled": tg_on, "token": tg_token.strip(), "chat_id": tg_chat.strip()},
        "discord": {"enabled": dc_on, "webhook": dc_hook.strip()},
        "rules": {"signal": sig_on, "signal_cooldown_days": int(sig_cd), "move": mv_on, "move_pct": float(mv_pct),
                  "events": ev_on, "event_days_before": int(ev_before)},
        "events": sorted(events, key=lambda e: (e["date"], e["time"])),
    }


new_cfg = collect()
bad_times = [e for e in new_cfg["events"] if alerts.event_time_kst(e) is None]
b1, b2, _ = st.columns([1, 1, 2])
if b1.button("💾 설정 저장", type="primary", width="stretch", disabled=bool(bad_times)):
    alerts.save_config(new_cfg)
    st.session_state["alerts_toast"] = "알림 설정을 저장했습니다."
    st.rerun()
if b2.button("📨 테스트 메시지 보내기", width="stretch", disabled=not alerts.enabled_channels(new_cfg)):
    ok, errors = alerts.send_all(new_cfg, f"✅ My Invest Desk 테스트 알림 · {now:%m/%d %H:%M}\n이 메시지가 보이면 연결 성공입니다.")
    for ch in ok:
        st.success(f"{'텔레그램' if ch == 'telegram' else '디스코드'}로 보냈습니다.")
    for e in errors:
        st.error(e)
if bad_times:
    st.error("시각은 HH:MM 형식으로 넣어 주세요: " + ", ".join(f"{e['date']} {e['title']}" for e in bad_times))
elif new_cfg != cfg:
    st.caption("✏️ 저장하지 않은 변경이 있습니다. (테스트 메시지는 지금 입력한 값으로 보냅니다)")

# ── 미리보기·지금 보내기 ──────────────────────────────────────
st.markdown("<div class='section-title'>지금 상태</div>", unsafe_allow_html=True)
deps = {"stocks": STOCKS, "get_history": fetch_history, "get_valuation": fetch_valuation}
with st.spinner("조건 확인 중…"):
    preview = alerts.run(cfg, dry_run=True, now=now, **deps)
if preview["alerts"]:
    st.markdown(f"아직 보내지 않은 알림 **{len(preview['alerts'])}건** (저장된 설정 기준)")
    st.code(preview["text"], language=None)
else:
    st.caption("지금 보낼 새 알림이 없습니다. (저장된 설정 기준, 이미 보낸 알림은 빠짐)")
if st.button("🚀 지금 확인하고 보내기", disabled=not preview["alerts"] or not alerts.enabled_channels(cfg)):
    res = alerts.run(cfg, now=datetime.now(alerts.KST), **deps)
    if res["sent"]:
        st.session_state["alerts_toast"] = f"알림 {len(res['alerts'])}건을 보냈습니다."
    for e in res["errors"]:
        st.error(e)
    if res["sent"]:
        st.rerun()

# ── 자동 실행 ─────────────────────────────────────────────────
st.markdown("<div class='section-title'>자동으로 받기</div>", unsafe_allow_html=True)
st.markdown("이 화면을 열어 두지 않아도 알림을 받으려면 Windows **작업 스케줄러**에 등록하세요. "
            "PowerShell에 아래 명령을 붙여넣으면 1시간마다 조건을 확인합니다 (PC가 켜져 있을 때만 동작).")
st.code(alerts.scheduler_command(60), language="powershell", wrap_lines=True)
st.caption('끄려면: schtasks /Delete /TN "MyInvestDesk Alerts" /F · 직접 한 번 실행: python alerts.py')

# ── 기록 ──────────────────────────────────────────────────────
log = alerts.read_log(20)
if log:
    st.markdown("<div class='section-title'>최근 보낸 알림</div>", unsafe_allow_html=True)
    st.dataframe(pd.DataFrame({
        "시각": [r["time"] for r in log], "건수": [r["count"] for r in log],
        "채널": [r["channels"].replace("telegram", "텔레그램").replace("discord", "디스코드") or "-" for r in log],
        "내용": [r["lines"] for r in log], "오류": [r["errors"] or "" for r in log],
    }), hide_index=True, width="stretch")

render_usage_sidebar()
