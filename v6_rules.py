#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""v6.1 口径公共规则：夜盘/日盘主键拆分、close_ts 单一对齐与保守看盘窗口。

权威规则（用户 2026-12-29 保守时间表）：
  * 每条 manifest 统一 natural_date / session / close_ts；
    session 仅 "night_2300" 或 "day_1500"；close_ts 为精确收盘北京时间戳 ISO。
  * upsert 主键 (name, natural_date, session)，夜盘与日盘永不互相覆盖。
  * 发布节奏（北京时间）：日盘主力 15:00 收盘后 19:15 发布、20:00 兜底；
    夜盘主力次日 06:30 发布（周二至周六）、08:00 兜底（周一至周六）。
  * 双阈值（后端任务目标 vs 前端浏览器红条宽限）：
    - 后端 v6_rules.py（供 19:15/20:00、06:30/08:00 发布与守门任务判定目标节点）：
      日盘切换 19:00、夜盘切换 次日 06:15；保证 19:15 主力与 20:00 守门目标均为
      当日 15:00 日盘，06:30 主力与 08:00 守门目标均为昨晚 23:00 夜盘。
    - 前端 freshness-guard（供浏览器弹红条宽限）：保留 20:15 与 08:15，
      给 20:00 / 08:00 兜底守门留 15 分钟缓冲，避免守门正在补跑时提前弹红条。
    - nightReady 统一：today - last >= 2 个自然日（跨周末/假期）时恒为 True；
      仅当 today - last == 1 天（紧邻次日清早）才比较 minutes >= NIGHT_CUT。
  * 节假日：回溯最近交易日时跳过周六、周日及 market_calendar.json 的 holidays。
"""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

CN_TZ = timezone(timedelta(hours=8))
NIGHT_SESSION = "night_2300"
DAY_SESSION = "day_1500"
NIGHT_VARIETIES = ("焦煤", "棕榈油", "沥青", "螺纹钢")
DAY_ONLY_VARIETIES = ("生猪", "鸡蛋")
ALL_VARIETIES = NIGHT_VARIETIES + DAY_ONLY_VARIETIES
SESSION_MAP = {
    "night": NIGHT_SESSION,
    "night_2300": NIGHT_SESSION,
    "day": DAY_SESSION,
    "day_1500": DAY_SESSION,
}
DAY_CUTOFF_MINUTES = 19 * 60        # 后端任务目标：19:00 起目标为当日 15:00 日盘收盘（前端宽限 20:15）
NIGHT_CUTOFF_MINUTES = 6 * 60 + 15  # 后端任务目标：次日 06:15 起目标为昨晚 23:00 夜盘收盘（前端宽限 08:15）
CALENDAR_PATH = Path(__file__).resolve().parent / "market_calendar.json"


def load_calendar():
    """读取 market_calendar.json，返回 (no_night_dates, holidays)。"""
    try:
        data = json.loads(CALENDAR_PATH.read_text(encoding="utf-8"))
    except Exception:
        data = {}
    return (list(data.get("no_night_dates") or []), list(data.get("holidays") or []))


def is_trading_day(d, holidays=None):
    """周一至周五且不在法定休市日 holidays 内。"""
    hol = set(holidays or [])
    return d.weekday() < 5 and d.isoformat() not in hol


def parse_close_ts(value):
    """解析 ISO close_ts，返回带 +08:00 时区的 datetime；失败返回 None。"""
    if not value:
        return None
    s = str(value).strip()
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=CN_TZ)
        return dt.astimezone(CN_TZ)
    except Exception:
        return None


def derive_fields(entry):
    """向后兼容旧记录：从 close_ts / quote.asof / 文件名推断 natural_date、session、close_ts。"""
    if not isinstance(entry, dict):
        return {}
    e = dict(entry)
    dt = parse_close_ts(e.get("close_ts"))
    natural_date = ""
    session = ""
    if dt is not None:
        natural_date = dt.strftime("%Y-%m-%d")
        session = NIGHT_SESSION if dt.hour >= 18 else DAY_SESSION
    else:
        asof = str((e.get("quote") or {}).get("asof") or "")
        m = __import__("re").search(r"(20\d{2}-\d{2}-\d{2})\s+(\d{2}:\d{2})", asof)
        if m:
            natural_date = m.group(1)
            hh = int(m.group(2).split(":")[0])
            if "夜盘" in asof or hh >= 18:
                session = NIGHT_SESSION
            elif "日盘" in asof or hh < 18:
                session = DAY_SESSION
        else:
            hp = str(e.get("html_path") or "")
            if "夜盘" in hp or "night" in hp.lower():
                session = NIGHT_SESSION
            elif "日盘" in hp or "day" in hp.lower():
                session = DAY_SESSION
            raw_session = str(e.get("session") or "")
            session = SESSION_MAP.get(raw_session, session)
            natural_date = str(e.get("date") or "")
        # 归属交易日不作为 natural_date：夜盘 12-28 23:00 的 natural_date 永远是 12-28
        if natural_date and session:
            hh = 23 if session == NIGHT_SESSION else 15
            dt = datetime.fromisoformat(f"{natural_date}T{hh:02d}:00:00+08:00")
    if not natural_date:
        natural_date = str(e.get("date") or "")
    if session not in (NIGHT_SESSION, DAY_SESSION):
        session = DAY_SESSION
    if dt is None and natural_date:
        hh = 23 if session == NIGHT_SESSION else 15
        dt = datetime.fromisoformat(f"{natural_date}T{hh:02d}:00:00+08:00")
    e["natural_date"] = natural_date
    e["session"] = session
    e["close_ts"] = dt.isoformat() if dt else ""
    # 兼容旧字段：date 与 natural_date 对齐，杜绝「归属交易日」混进主键
    e["date"] = natural_date
    return e


def upsert_key(entry):
    e = derive_fields(entry)
    return (e.get("name") or e.get("symbol") or "", e.get("natural_date", ""), e.get("session", ""))


def merge_manifest(left, right):
    """按 (name, natural_date, session) 合并去重，close_ts/updated_at 取最新。"""
    merged = {}
    for src in (left or [], right or []):
        for raw in src:
            if not isinstance(raw, dict):
                continue
            e = derive_fields(raw)
            key = upsert_key(e)
            if not key[0] or not key[1]:
                continue
            old = merged.get(key)
            if old is None:
                merged[key] = e
                continue
            old_ts = parse_close_ts(old.get("close_ts"))
            new_ts = parse_close_ts(e.get("close_ts"))
            old_upd = str(old.get("updated_at") or "")
            new_upd = str(e.get("updated_at") or "")
            # 同一主键：优先 close_ts 更新的；再优先 updated_at 更新的；字段互补
            if (new_ts, new_upd) >= (old_ts, old_upd):
                combined = dict(old)
                combined.update({k: v for k, v in e.items() if v not in (None, "")})
                merged[key] = combined
            else:
                combined = dict(e)
                combined.update({k: v for k, v in old.items() if v not in (None, "")})
                merged[key] = combined
    return sorted(merged.values(),
                  key=lambda e: (e.get("close_ts") or "", e.get("natural_date") or "",
                                 e.get("name") or "", e.get("session") or ""))


def latest_by_variety(items):
    """取每个品种 close_ts 最大的条目（旧记录用自然生成的 close_ts 兜底）。"""
    latest = {}
    for raw in items or []:
        e = derive_fields(raw)
        key = e.get("name") or e.get("symbol") or ""
        if not key:
            continue
        ts = e.get("close_ts") or ""
        old = latest.get(key)
        if old is None:
            latest[key] = e
            continue
        old_e = derive_fields(old)
        if (ts, str(e.get("updated_at") or "")) > (old_e.get("close_ts") or "",
                                                   str(old_e.get("updated_at") or "")):
            latest[key] = e
    return latest


def next_trading_date(natural_date, holidays=None):
    """夜盘归属交易日：自然日之后的下一个交易日（跳过周末与 holidays）。"""
    d = datetime.fromisoformat(f"{natural_date}T00:00:00+08:00").date()
    for k in range(1, 15):
        cand = d + timedelta(days=k)
        if is_trading_day(cand, holidays):
            return cand.isoformat()
    return (d + timedelta(days=1)).isoformat()


def expected_state(now=None, no_night_dates=None, holidays=None):
    """按后端任务目标阈值（19:00 / 次日 06:15）推导各品种应有的权威 close_ts。

    前端浏览器红条宽限阈值（20:15 / 08:15）另见 freshness_guard_snippet.html。
    返回：
      * per_variety / authoritative：按 19:00、次日 06:15 切换后的严格权威节点；
        校验时允许页面数据 >= 该节点（已提前发布更新版不算过期）。
      * min_per_variety / min_authoritative：次日 06:15 前夜盘尚未到点时的
        最低线（上一交易日 15:00 日盘收盘）。
    """
    now = now or datetime.now(CN_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=CN_TZ)
    now = now.astimezone(CN_TZ)
    no_night = set(no_night_dates or [])
    hol = set(holidays or [])
    today = now.date()
    minutes = now.hour * 60 + now.minute
    # 最近交易日 D：D < today，或 (D == today 且已过 19:00 后端日盘切换窗口)
    last = None
    for k in range(0, 20):
        cand = today - timedelta(days=k)
        if not is_trading_day(cand, hol):
            continue
        if cand == today and minutes < DAY_CUTOFF_MINUTES:
            continue
        last = cand
        break
    if last is None:
        for k in range(1, 20):
            cand = today - timedelta(days=k)
            if is_trading_day(cand, hol):
                last = cand
                break
    if last is None:
        last = today
    day_ts = f"{last.isoformat()}T15:00:00+08:00"
    night_ts = f"{last.isoformat()}T23:00:00+08:00"
    night_allowed = last.isoformat() not in no_night
    # 夜盘权威生效：跨周末/假期（today-last >= 2 天）恒为 True；
    # 仅紧邻次日清早（today-last == 1 天）才比较 minutes >= 06:15。
    gap_days = (today - last).days
    if gap_days <= 0:
        night_ready = False
    elif gap_days >= 2:
        night_ready = True
    else:
        night_ready = minutes >= NIGHT_CUTOFF_MINUTES
    night_active = night_ready and night_allowed
    if night_active:
        per = {v: night_ts for v in NIGHT_VARIETIES}
        per.update({v: day_ts for v in DAY_ONLY_VARIETIES})
        authoritative = night_ts
    else:
        per = {v: day_ts for v in ALL_VARIETIES}
        authoritative = day_ts
    # 守门最低线：后端 06:15 前夜盘主力（06:30）尚未到点，
    # 只要求 last 的 15:00 日盘收盘；06:15 之后与 per 一致。
    min_per = dict(per) if night_active else {v: day_ts for v in ALL_VARIETIES}
    return {
        "per_variety": per,
        "authoritative": authoritative,
        "min_per_variety": min_per,
        "min_authoritative": max(min_per.values()),
        "authoritative_date": last.isoformat(),
        "night_active": night_active,
        "night_suppressed": night_ready and not night_allowed,
        "day_cutoff": "19:00",
        "night_cutoff": "次日06:15",
        "frontend_day_cutoff": "20:15",
        "frontend_night_cutoff": "次日08:15",
        "now": now.isoformat(),
    }


def parse_dateline_close_ts(text):
    """从首页「数据截至：YYYY-MM-DD HH:MM（夜盘收盘|日盘收盘）」解析 close_ts。"""
    import re
    m = re.search(r"数据截至[：:]\s*(20\d{2}-\d{2}-\d{2})\s*(\d{2}:\d{2})[（(](夜盘收盘|日盘收盘)", text or "")
    if not m:
        return ""
    hh = 23 if m.group(3) == "夜盘收盘" else 15
    return f"{m.group(1)}T{hh:02d}:00:00+08:00"
