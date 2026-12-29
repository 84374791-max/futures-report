#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""v6 口径公共规则：夜盘/日盘主键拆分与 close_ts 单一对齐。

权威规则（用户 2026-12-29 明确）：
  * 每条 manifest 统一 natural_date / session / close_ts；
    session 仅 "night_2300" 或 "day_1500"；close_ts 为精确收盘北京时间戳 ISO。
  * upsert 主键 (name, natural_date, session)，夜盘与日盘永不互相覆盖。
  * 工作日 15:25~23:12：六品种最新权威节点均为当日 15:00 日盘收盘。
  * 工作日 23:12 之后至次一工作日 15:25 前：JM/P/BU/RB 为最近交易日 23:00
    夜盘收盘（并列同日 15:00 日盘收盘），LH/JD 仍为最近交易日 15:00 日盘收盘。
  * 节假日前夜 / 交易所无夜盘豁免：no_night_dates 中的自然日当晚不要求
    night_2300，保持当日 day_1500 为最新权威节点。
"""
from datetime import datetime, timedelta, timezone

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


def next_trading_date(natural_date):
    """夜盘归属交易日：自然日的下一个工作日（周一至周五）。"""
    d = datetime.fromisoformat(f"{natural_date}T00:00:00+08:00").date()
    for k in range(1, 5):
        cand = d + timedelta(days=k)
        if cand.weekday() < 5:
            return cand.isoformat()
    return (d + timedelta(days=1)).isoformat()


def expected_state(now=None, no_night_dates=None):
    """按当前北京时间推导各品种应有的权威 close_ts。"""
    now = now or datetime.now(CN_TZ)
    if now.tzinfo is None:
        now = now.replace(tzinfo=CN_TZ)
    now = now.astimezone(CN_TZ)
    no_night = set(no_night_dates or [])
    today = now.date()
    minutes = now.hour * 60 + now.minute
    last = None
    for k in range(0, 12):
        cand = today - timedelta(days=k)
        if cand.weekday() >= 5:
            continue
        if cand == today and minutes < 15 * 60 + 25:
            continue
        last = cand
        break
    if last is None:
        last = today
    day_ts = f"{last.isoformat()}T15:00:00+08:00"
    night_ready = (last == today and minutes >= 23 * 60 + 12) or (last < today)
    night_allowed = last.isoformat() not in no_night
    night_active = night_ready and night_allowed
    if night_active:
        night_ts = f"{last.isoformat()}T23:00:00+08:00"
        per = {v: night_ts for v in NIGHT_VARIETIES}
        per.update({v: day_ts for v in DAY_ONLY_VARIETIES})
        authoritative = night_ts
    else:
        per = {v: day_ts for v in ALL_VARIETIES}
        authoritative = day_ts
    return {
        "per_variety": per,
        "authoritative": authoritative,
        "authoritative_date": last.isoformat(),
        "night_active": night_active,
        "night_suppressed": night_ready and not night_allowed,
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
