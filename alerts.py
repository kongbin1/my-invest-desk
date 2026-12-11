"""
알림 — 🟢 매수 관심 구간 진입, 급등락, 경제 일정(FOMC·CPI)을 텔레그램/디스코드로 보낸다.
Streamlit 없이 동작. Windows 작업 스케줄러에서 주기적으로 실행:  python alerts.py
(조건을 확인해 아직 보내지 않은 알림만 한 메시지로 묶어 전송)

파일 (모두 git 제외)
- my_alerts.json          : 채널 설정 — 봇 토큰·웹훅 주소가 들어 있으니 절대 공유 금지
- cache/alert_state.json  : 이미 보낸 알림 (중복 방지)
- cache/alert_log.csv     : 보낸 기록
"""
from __future__ import annotations

import copy
import csv
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import requests

import market
import store

KST = ZoneInfo("Asia/Seoul")
ET = ZoneInfo("America/New_York")
CONFIG_FILE = store.ROOT / "my_alerts.json"
STATE_FILE = store.CACHE_DIR / "alert_state.json"
LOG_FILE = store.CACHE_DIR / "alert_log.csv"
TELEGRAM_API = "https://api.telegram.org"
DISCORD_PREFIXES = ("https://discord.com/api/webhooks/", "https://discordapp.com/api/webhooks/",
                    "https://ptb.discord.com/api/webhooks/", "https://canary.discord.com/api/webhooks/")
STATE_KEEP_DAYS = 45
MOVE_FRESH_DAYS = 4  # 마지막 거래일이 이보다 오래됐으면 급등락 알림 안 함 (주말·연휴 감안)

# 미국 동부 시간 기준. FOMC는 회의 둘째 날 14:00 결정 발표, CPI는 08:30 발표.
# 출처: federalreserve.gov FOMC 일정(2026-11-12 개정), bls.gov CPI 발표 일정 — 일정은 바뀔 수 있으니 화면에서 고칠 수 있음
_FOMC = ["2026-12-09", "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09", "2027-07-28",
         "2027-09-15", "2027-11-17", "2028-01-26"]
_CPI = ["2026-12-10", "2027-01-13", "2027-02-11", "2027-03-10", "2027-04-13", "2027-05-12", "2027-06-10",
        "2027-07-14", "2027-08-11", "2027-09-14", "2027-10-14", "2027-11-10", "2027-12-10"]
DEFAULT_EVENTS = sorted(
    [{"date": d, "time": "14:00", "title": "FOMC 금리 결정"} for d in _FOMC]
    + [{"date": d, "time": "08:30", "title": "미국 CPI 발표"} for d in _CPI],
    key=lambda e: e["date"],
)

DEFAULT_CONFIG = {
    "telegram": {"enabled": False, "token": "", "chat_id": ""},
    "discord": {"enabled": False, "webhook": ""},
    "rules": {
        "signal": True, "signal_cooldown_days": 7,   # 관심 구간에 머무는 동안 며칠마다 다시 알릴지
        "move": True, "move_pct": 5.0,               # 하루 등락률 ±N% 이상
        "events": True, "event_days_before": 1,      # 일정 N일 전 + 당일
    },
    "events": DEFAULT_EVENTS,
}


# ──────────────────────────────────────────────────────────────
# 설정·상태
# ──────────────────────────────────────────────────────────────
def load_config() -> dict:
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    saved = store.read_json(CONFIG_FILE, {})
    if isinstance(saved, dict):
        for k in ("telegram", "discord", "rules"):
            if isinstance(saved.get(k), dict):
                cfg[k].update(saved[k])
        if isinstance(saved.get("events"), list):
            cfg["events"] = saved["events"]
    return cfg


def save_config(cfg: dict) -> None:
    store.write_json(CONFIG_FILE, cfg)


def load_state() -> dict:
    s = store.read_json(STATE_FILE, {})
    return s if isinstance(s, dict) else {}


def save_state(state: dict, now: datetime) -> None:
    cutoff = (now - timedelta(days=STATE_KEEP_DAYS)).isoformat()
    state = {k: v for k, v in state.items() if str(v) >= cutoff}
    store.write_json(STATE_FILE, state)


def mask(secret: str) -> str:
    secret = secret or ""
    return f"••••{secret[-4:]}" if len(secret) > 8 else ("••••" if secret else "")


def _scrub(msg: str, *secrets: str) -> str:
    """에러 메시지에 토큰·웹훅 주소가 섞여 나오지 않게 (requests 예외는 URL을 그대로 담는다)."""
    for s in secrets:
        if s:
            msg = msg.replace(s, "***")
    return msg


# ──────────────────────────────────────────────────────────────
# 전송
# ──────────────────────────────────────────────────────────────
def send_telegram(token: str, chat_id: str, text: str) -> str | None:
    """성공하면 None, 실패하면 (토큰을 가린) 에러 메시지."""
    token, chat_id = (token or "").strip(), str(chat_id or "").strip()
    if not token or not chat_id:
        return "텔레그램: 봇 토큰과 chat ID를 모두 넣어 주세요"
    try:
        r = requests.post(f"{TELEGRAM_API}/bot{token}/sendMessage", timeout=10,
                          json={"chat_id": chat_id, "text": text[:4000], "disable_web_page_preview": True})
        if r.ok:
            return None
        try:
            desc = r.json().get("description") or r.status_code
        except ValueError:
            desc = r.status_code
        return _scrub(f"텔레그램 전송 실패: {desc}", token)
    except requests.RequestException as e:
        return _scrub(f"텔레그램 연결 실패: {type(e).__name__}", token)


def telegram_chats(token: str) -> tuple[list[dict], str | None]:
    """봇에게 최근 메시지를 보낸 채팅 목록 (chat ID 찾기용) → ([{id, name}], 에러)."""
    token = (token or "").strip()
    if not token:
        return [], "봇 토큰을 먼저 넣어 주세요"
    try:
        r = requests.get(f"{TELEGRAM_API}/bot{token}/getUpdates", timeout=10)
        data = r.json()
    except (requests.RequestException, ValueError) as e:
        return [], _scrub(f"텔레그램 연결 실패: {type(e).__name__}", token)
    if not data.get("ok"):
        return [], _scrub(f"텔레그램 오류: {data.get('description', r.status_code)}", token)
    chats = {}
    for u in data.get("result", []):
        msg = u.get("message") or u.get("channel_post") or u.get("my_chat_member") or {}
        c = msg.get("chat") or {}
        if "id" in c:
            name = c.get("title") or " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x) or c.get("username") or ""
            chats[str(c["id"])] = {"id": str(c["id"]), "name": name}
    return list(chats.values()), None


def is_discord_webhook(url: str) -> bool:
    return (url or "").strip().startswith(DISCORD_PREFIXES)


def send_discord(webhook: str, text: str) -> str | None:
    webhook = (webhook or "").strip()
    if not webhook:
        return "디스코드: 웹훅 주소를 넣어 주세요"
    try:
        r = requests.post(webhook, json={"content": text[:1990]}, timeout=10)
        if r.ok:
            return None
        return _scrub(f"디스코드 전송 실패: HTTP {r.status_code}", webhook)
    except requests.RequestException as e:
        return _scrub(f"디스코드 연결 실패: {type(e).__name__}", webhook)


def enabled_channels(cfg: dict) -> list[str]:
    out = []
    if cfg["telegram"].get("enabled"):
        out.append("telegram")
    if cfg["discord"].get("enabled"):
        out.append("discord")
    return out


def send_all(cfg: dict, text: str) -> tuple[list[str], list[str]]:
    """켜진 채널로 전송 → (성공한 채널, 에러 목록)."""
    ok, errors = [], []
    for ch in enabled_channels(cfg):
        if ch == "telegram":
            err = send_telegram(cfg["telegram"].get("token", ""), cfg["telegram"].get("chat_id", ""), text)
        else:
            err = send_discord(cfg["discord"].get("webhook", ""), text)
        (errors.append(err) if err else ok.append(ch))
    return ok, errors


# ──────────────────────────────────────────────────────────────
# 조건 확인
# ──────────────────────────────────────────────────────────────
def event_time_kst(ev: dict) -> datetime | None:
    """미국 동부 시간 일정 → 한국 시간 (서머타임 자동 반영)."""
    try:
        d = date.fromisoformat(str(ev["date"])[:10])
        hh, mm = (int(x) for x in str(ev.get("time") or "00:00").split(":")[:2])
        return datetime(d.year, d.month, d.day, hh, mm, tzinfo=ET).astimezone(KST)
    except (KeyError, ValueError, TypeError):
        return None


def upcoming_events(events: list[dict], now: datetime, limit: int = 6) -> list[tuple[datetime, dict]]:
    items = [(t, e) for e in events if (t := event_time_kst(e)) and t >= now]
    return sorted(items, key=lambda x: x[0])[:limit]


def _fmt_price(p: float | None, mk: str) -> str:
    if p is None:
        return "N/A"
    return f"₩{p:,.0f}" if mk == "KR" else f"${p:,.2f}"


def _when(t: datetime, now: datetime) -> str:
    days = (t.date() - now.date()).days
    day = {0: "오늘", 1: "내일", 2: "모레"}.get(days, f"{days}일 뒤")
    return f"{day}({t:%m/%d}) {t:%H:%M}"


def check(cfg: dict, state: dict, now: datetime | None = None, stocks: dict | None = None,
          get_history: Callable = market.fetch_history, get_valuation: Callable = market.fetch_valuation) -> list[dict]:
    """
    지금 보낼 알림 목록 [{key, kind, line}] — state에 이미 있는 key는 뺀다.
    kind: signal(관심 구간) / move(급등락) / event(일정)
    """
    now = now or datetime.now(KST)
    rules = cfg["rules"]
    stocks = stocks if stocks is not None else store.load_stocks()
    out: list[dict] = []

    if rules.get("signal") or rules.get("move"):
        cooldown = timedelta(days=float(rules.get("signal_cooldown_days") or 7))
        move_pct = float(rules.get("move_pct") or 5)
        for t, m in stocks.items():
            hist = get_history(t, m.get("fdr"))  # 화면의 캐시와 같은 인자로 (대시보드와 캐시 공유)
            q = market.quote_from_history(hist)
            if q["price"] is None:
                continue
            if rules.get("signal"):
                v = get_valuation(t, m.get("naver"))
                reasons = market.signal_reasons(q, v)
                key = f"signal:{t}"
                if reasons:
                    last = state.get(key)
                    if not last or now - datetime.fromisoformat(last) >= cooldown:
                        out.append({"key": key, "kind": "signal",
                                    "line": f"{m['name']} {_fmt_price(q['price'], m['market'])} — {', '.join(reasons)}"})
                elif key in state:
                    state.pop(key)  # 관심 구간을 벗어나면 다음에 다시 들어올 때 바로 알림
            day = hist.index[-1].date()
            recent = (now.date() - day).days <= MOVE_FRESH_DAYS  # PC가 꺼져 있던 동안의 지난 등락은 알리지 않음
            if rules.get("move") and recent and q["chg_pct"] is not None and abs(q["chg_pct"]) >= move_pct:
                key = f"move:{t}:{day}:{'up' if q['chg_pct'] > 0 else 'down'}"
                if key not in state:
                    icon = "🔺" if q["chg_pct"] > 0 else "🔻"
                    out.append({"key": key, "kind": "move",
                                "line": f"{icon} {m['name']} {q['chg_pct']:+.1f}% ({day:%m/%d}, {_fmt_price(q['price'], m['market'])})"})

    if rules.get("events"):
        before = int(rules.get("event_days_before") or 0)
        for t, ev in upcoming_events(cfg.get("events") or [], now, limit=50):
            days = (t.date() - now.date()).days
            if days > before:
                continue
            key = f"event:{ev['date']}:{ev['title']}:{'D0' if days == 0 else 'D-' + str(days)}"
            if key not in state:
                out.append({"key": key, "kind": "event", "line": f"{ev['title']} — {_when(t, now)} (한국 시간)"})
    return out


SECTIONS = [("signal", "🟢 매수 관심 구간"), ("move", "⚡ 급등락"), ("event", "📅 다가오는 일정")]


def compose(alerts: list[dict], now: datetime) -> str:
    parts = [f"📊 My Invest Desk 알림 · {now:%m/%d %H:%M}"]
    for kind, title in SECTIONS:
        lines = [a["line"] for a in alerts if a["kind"] == kind]
        if lines:
            parts.append(title + "\n" + "\n".join(f"• {x}" for x in lines))
    return "\n\n".join(parts)


def _log(now: datetime, alerts: list[dict], channels: list[str], errors: list[str]) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    new = not LOG_FILE.exists()
    with LOG_FILE.open("a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["time", "count", "kinds", "channels", "errors", "lines"])
        w.writerow([now.strftime("%Y-%m-%d %H:%M"), len(alerts), ",".join(sorted({a["kind"] for a in alerts})),
                    ",".join(channels), " / ".join(errors), " | ".join(a["line"] for a in alerts)])


def read_log(limit: int = 30) -> list[dict]:
    try:
        with LOG_FILE.open(encoding="utf-8-sig") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError:
        return []
    return rows[::-1][:limit]


def run(cfg: dict | None = None, dry_run: bool = False, now: datetime | None = None, **deps) -> dict:
    """
    조건 확인 → 새 알림을 한 메시지로 묶어 전송 → 보낸 것만 상태에 기록.
    모든 채널이 실패하면 상태를 남기지 않아 다음 실행 때 다시 보낸다.
    """
    cfg = cfg or load_config()
    now = now or datetime.now(KST)
    state = load_state()
    alerts = check(cfg, state, now, **deps)
    result = {"alerts": alerts, "text": compose(alerts, now) if alerts else "", "sent": [], "errors": []}
    if dry_run or not alerts:
        if not dry_run:
            save_state(state, now)  # 관심 구간 이탈 정리 반영
        return result
    if not enabled_channels(cfg):
        result["errors"] = ["켜진 알림 채널이 없습니다"]
        return result
    sent, errors = send_all(cfg, result["text"])
    result.update(sent=sent, errors=errors)
    if sent:
        for a in alerts:
            state[a["key"]] = now.isoformat()
        save_state(state, now)
    _log(now, alerts, sent, errors)
    return result


def scheduler_command(every_minutes: int = 60) -> str:
    """Windows 작업 스케줄러 등록 명령 (콘솔 창이 뜨지 않게 pythonw 사용)."""
    py = Path(sys.executable)
    pyw = py.with_name("pythonw.exe")
    exe = pyw if pyw.exists() else py
    script = Path(__file__).resolve()
    return (f'schtasks /Create /TN "MyInvestDesk Alerts" /SC MINUTE /MO {every_minutes} '
            f'/TR "\\"{exe}\\" \\"{script}\\"" /F')


if __name__ == "__main__":
    res = run()
    n = len(res["alerts"])
    if res["errors"]:
        print(f"알림 {n}건 · 전송 실패: {' / '.join(res['errors'])}")
        sys.exit(1)
    print(f"알림 {n}건 · 전송: {', '.join(res['sent']) or '없음'}")
