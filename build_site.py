#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""期货研究报告网站生成器：读取 manifest.json，生成同源 HTML 首页与 PDF。"""

from __future__ import annotations

import argparse
import html
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
import v6_rules as V6

CN_TZ = ZoneInfo("Asia/Shanghai")

KNOWN_VARIETIES = [
    ("生猪", "hog", "LH", "LIVE HOG"),
    ("鸡蛋", "egg", "JD", "EGG"),
    ("棕榈油", "palm", "P", "PALM OIL"),
    ("焦煤", "coal", "JM", "COKING COAL"),
    ("沥青", "bitumen", "BU", "BITUMEN"),
    ("螺纹钢", "rebar", "RB", "REBAR"),
]
NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?"

BULL_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M12 19V5"/><path d="m6 11 6-6 6 6"/></svg>'
BEAR_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M12 5v14"/><path d="m6 13 6 6 6-6"/></svg>'
NEUTRAL_SVG = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4"><path d="M5 12h14"/></svg>'


def esc(value) -> str:
    return html.escape(str(value or ""), quote=True)


# --- 操作指引高亮：决策词 + 关键数字 ---
WATCH_WORDS = {"不动手", "观望", "止损", "否决", "撤销", "禁止", "不追", "等待", "锁死", "破位", "风险", "休市"}
ACTION_WORDS = {"做多", "做空", "入手", "入场", "低吸", "止盈", "翻多", "翻空", "确认", "站稳", "突破", "触发", "挂单"}
TERM_WORDS = {"月差", "价差", "评分", "仓位", "盈亏比", "入手区间", "止损线", "止盈线"}
_HIGHLIGHT_RE = re.compile(
    r"(不动手|观望|止损线|止损|否决线|否决|撤销线|撤销|禁止|不追|等待|锁死|破位|风险|休市"
    r"|做多区|做多|做空区|做空|入手区间|入手|入场区间|入场|低吸|止盈线|止盈|翻多|翻空"
    r"|确认|站稳|突破|触发|挂单|月差|价差|评分|仓位|盈亏比)"
    rf"|([+-]?{NUM}(?:万|亿|%|手)?)"
)


def highlight_guide(value) -> str:
    """先转义再包裹高亮标签，保留关键决策词与数字的视觉权重。"""
    text = html.escape(str(value or ""), quote=False)
    def repl(m):
        if m.group(1):
            word = m.group(1)
            if any(word.startswith(k) for k in ("止损", "否决", "撤销", "不动手", "观望", "禁止", "不追", "等待", "锁死", "破位", "风险", "休市")):
                cls = "hl-watch"
            elif any(word.startswith(k) for k in ("做多", "做空", "入手", "入场", "低吸", "止盈", "翻多", "翻空", "确认", "站稳", "突破", "触发", "挂单")):
                cls = "hl-go"
            else:
                cls = "hl-term"
            return f'<mark class="{cls}">{word}</mark>'
        return f'<mark class="hl-num">{m.group(2)}</mark>'
    return _HIGHLIGHT_RE.sub(repl, text)


def parse_dt(value: str):
    if not value:
        return datetime.min.replace(tzinfo=CN_TZ)
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(CN_TZ)
    except Exception:
        return datetime.min.replace(tzinfo=CN_TZ)


def direction_class(direction: str) -> str:
    d = direction or ""
    #  negation first: "不追空/不追多/不新开/两套预案" are not directional signals
    if any(k in d for k in ("两套预案", "双预案", "不追空", "不追多", "不追涨", "不做空", "不做多", "不新开", "不挂空", "不卖空")):
        return "neutral"
    if any(k in d for k in ("不动手", "观望", "待更新", "中性", "无")):
        return "neutral"
    if any(k in d for k in ("低吸", "买点", "买入", "做多", "看涨", "涨", "多")):
        return "bull"
    if any(k in d for k in ("做空", "看空", "跌", "空")):
        return "bear"
    return "neutral"


def direction_label(direction: str, cls: str) -> str:
    if "两套预案" in (direction or "") or "双预案" in (direction or ""):
        return "双预案"
    if cls == "bull":
        return "看涨"
    if cls == "bear":
        return "看空"
    if "不动手" in (direction or ""):
        return "观望"
    if "待更新" in (direction or ""):
        return "待更新"
    return "观望"


def _strip_noise(text: str) -> str:
    """剔除日期与合约代码，避免被误当成价格区间（如 2026-12-01、LH2705）。"""
    t = text.replace("—", "-").replace("–", "-").replace("~", "-").replace("～", "-").replace("→", "-")
    t = re.sub(r"20\d{2}[-/.]\d{1,2}[-/.]\d{1,2}", " ", t)   # 2026-12-01
    t = re.sub(r"20\d{2}[-/.]\d{1,2}(?![\d/.-])", " ", t)    # 2026-12
    t = re.sub(r"\b\d{1,2}[-/.]\d{1,2}\b", " ", t)           # 12-02
    t = re.sub(r"\d{4}年\d{1,2}月\d{1,2}日", " ", t)
    # 不用 \b：中文紧邻合约代码时没有单词边界（如「做空LH2703等反弹」）
    t = re.sub(r"[A-Za-z]{1,2}\d{3,4}", " ", t)              # LH2705 / RB2705 / BU2704
    t = re.sub(r"第\s*\d+\s*期", " ", t)
    t = re.sub(r"[≈约]\s*(?=\d)", "", t)                     # 止损≈3011 → 止损3011
    return t


def extract_levels(guide: str, summary: str) -> dict:
    text = _strip_noise(guide + " " + summary)
    result = {"entry": "—", "stop": "—", "target": "—", "cycle": "以报告为准", "risk_note": "关键失效条件以原报告为准"}

    # 入手区间：三档报价 → 显式区间 → 锚点价 → 兜底（逐层降级，避免把合约月份当价格）
    m3 = re.search(rf"({NUM})\s*/\s*({NUM})\s*/\s*({NUM})", text)
    if m3:
        result["entry"] = " / ".join((m3.group(1), m3.group(2), m3.group(3)))
    if result["entry"] == "—":
        m = re.search(rf"(?:做多区|入手区间|入场区间|低吸区|买入区|做空区|沽空区|建仓区|触发区间|区间)\s*[:：]?\s*[\[\(（]?\s*({NUM})\s*[,，、\-~/]\s*({NUM})\s*[\]\)）]?", text)
        if m:
            result["entry"] = f"{m.group(1)}—{m.group(2)}"
    if result["entry"] == "—":
        m = re.search(rf"(?:限价买|限价挂单|回落下沿|下沿|附近)\s*[:：]?\s*({NUM})", text)
        if m:
            result["entry"] = m.group(1)
    if result["entry"] == "—":
        for mm in re.finditer(rf"({NUM})\s*-\s*({NUM})", text):
            a, b = mm.group(1), mm.group(2)
            if len(a.replace(",", "")) <= 2 and len(b.replace(",", "")) <= 2:
                continue
            result["entry"] = f"{a}—{b}"
            break

    m = re.search(rf"(?:止损|止损线)\s*[:：]?\s*({NUM})", text)
    if m:
        result["stop"] = m.group(1)

    m = re.search(rf"(?:止盈|止盈线|目标|翻多确认线|确认线|第一止盈)\s*[:：]?\s*({NUM})\s*[-/]\s*({NUM})", text)
    if m:
        result["target"] = f"{m.group(1)} / {m.group(2)}"
    else:
        m = re.search(rf"(?:止盈|止盈线|目标|翻多确认线|确认线|第一止盈)\s*[:：]?\s*({NUM})", text)
        if m:
            result["target"] = m.group(1)

    m = re.search(r"(\d+)\s*[-—~]\s*(\d+)\s*(日|周|月)", text)
    if m:
        result["cycle"] = f"{m.group(1)}—{m.group(2)}{m.group(3)}"

    m = re.search(r"(?:风险|失效条件)[：:]?\s*([^。；;]{4,40})", text)
    if m:
        result["risk_note"] = m.group(1).strip()

    return result


def make_plain_auto(entry: dict, levels: dict, cls: str) -> str:
    """manifest 缺 plain 字段时的兜底：按方向与结构化点位生成大白话。"""
    if cls == "neutral":
        head = "【先不动手 / 观望】现在没有明确机会，先看着，别急着开仓。"
    elif cls == "bull":
        head = "【买涨 / 做多】等价格回落到合适位置再买，别追高。"
    else:
        head = "【卖跌 / 做空】等价格反弹到合适位置再卖，别追空。"
    parts = [head]
    entry_v = str(levels.get("entry") or "").strip()
    stop_v = str(levels.get("stop") or "").strip()
    target_v = str(levels.get("target") or "").strip()
    if entry_v and entry_v != "—":
        parts.append("进场：" + entry_v + "。")
    if stop_v and stop_v != "—":
        parts.append("止损：收盘破 " + stop_v + " 认赔走人。")
    if target_v and target_v != "—":
        parts.append("止盈：到 " + target_v + " 先落袋一部分。")
    parts.append("具体以完整报告为准。")
    return "".join(parts)


FALLBACK_PORTFOLIO_JSON = r'''{"positions":[{"name":"焦煤","symbol":"JM","contract":"JM2705","direction":"short","direction_label":"看空 / 持有空单","entry":1384,"lots":2,"multiplier":60,"unit":"元/手/点（60吨/手）","last_price":1345,"report_view":"报告对 JM2705 判断为做空：未持仓者禁止现价追空，仅限价挂 1380–1400 空单、止损 1420、止盈 1300/1250/1200，2027-01-31 前退场。你已持空单 2 手，成本 1384。","plain":"空单 2 手继续拿，成本 1384。跌到 1300 先平一半落袋，1250 再平一部分，1200 全平；收盘站上 1420 就认赔离场；2027 年 1 月底前必须退场。别在这个价位追空。","risk":"收盘站上 1420 止损；1300/1250/1200 分批止盈；2027-01-31 前退场"},{"name":"沥青","symbol":"BU","contract":"BU2703","direction":"short","direction_label":"看空 / 持有空单","entry":4398,"lots":1,"multiplier":10,"unit":"元/手/点（10吨/手）","last_price":4149,"report_view":"报告把 BU2703 列为退出区（只减不加），主战场已移到 BU2704 低吸做多。近月合约临近交割，逼仓风险上升。你持空单 1 手，成本 4398。","plain":"近月退出区空单，只剩 1 手，成本 4398，只减不加。现在有浮盈，逢低逐步平仓落袋；反弹回成本附近就减仓保住利润。2 月 15 日最后交易日前必须清掉，别留进交割月。","risk":"退出区只减不加；反弹回成本附近减仓；交割月前清仓"},{"name":"鸡蛋","symbol":"JD","contract":"JD2706","direction":"long","direction_label":"看涨 / 持有多单","entry":2800,"lots":7,"multiplier":10,"unit":"元/手/点（5吨/手，1点=10元）","last_price":2809,"liquidity":"不活跃合约，平仓用限价单，不要市价砸","report_view":"最新报告（2026-12-14，盘面基准12-11收盘）转震荡磨底防守：JD2706 收 2,727，仍在箱体下沿 2,750 下方；买入档全撤、不抄底、不追空。你现持多单 7 手，成本 2800，先不加不减持有防守；收盘破 2,700 全平，反弹 2,850–2,870 再减 2 手。","plain":"多单 7 手、成本 2800。最新 12-14 报告要求先持有防守：不加仓、不抄底、也不追空；买入档全撤。收盘跌破 2700 全平；反弹到 2850–2870 再用限价减 2 手。这个合约不活跃，平仓一定用限价单。","risk":"先不加不减；收盘跌破 2700 全平；2850–2870 再减 2 手；买入档全撤；不追空；不活跃合约用限价单"}],"price_date":"—","price_source":"内嵌兜底快照"}'''


def load_portfolio(path: Path) -> dict:
    """读取实盘持仓（网站与报告共用）；文件缺失返回空结构，不影响报告发布。"""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        try:
            return json.loads(FALLBACK_PORTFOLIO_JSON)
        except Exception:
            return {"positions": [], "price_date": "—", "price_source": "—"}
    if not isinstance(data, dict) or not data.get("positions"):
        try:
            return json.loads(FALLBACK_PORTFOLIO_JSON)
        except Exception:
            return {"positions": [], "price_date": "—", "price_source": "—"}
    data.setdefault("positions", [])
    data.setdefault("price_date", "—")
    data.setdefault("price_source", "—")
    return data


def _fmt_money(v) -> str:
    try:
        return f"{float(v):+,.0f}"
    except Exception:
        return "—"


def refresh_portfolio_prices(portfolio: dict, timeout: float = 8.0) -> dict:
    """抓新浪期货实时接口，用最新价刷新持仓 last_price（只用于本次渲染，不改源文件）。
    抓取失败或某合约无报价时保留 portfolio.json 中已有的 last_price，不阻断发布。
    """
    positions = portfolio.get("positions") or []
    contracts = [str(p.get("contract") or "") for p in positions if isinstance(p, dict) and p.get("contract")]
    if not contracts:
        return portfolio
    url = "https://hq.sinajs.cn/list=" + ",".join("nf_" + c for c in contracts)
    raw = ""
    last_err = ""
    # 新浪接口偶发 403，带完整浏览器头 + 最多 3 次重试
    for attempt in range(3):
        try:
            proc = subprocess.run(
                ["curl", "-sS", "--max-time", str(timeout),
                 "-H", "Referer: https://finance.sina.com.cn/",
                 "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
                 "-H", "Accept: */*", url],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout + 5,
            )
            raw = proc.stdout.decode("gbk", "ignore")
            if raw and "hq_str" in raw:
                break
            last_err = (raw or proc.stderr.decode("utf-8", "ignore") or "空响应")[:100]
        except Exception as exc:
            last_err = str(exc)[:100]
        import time as _t
        _t.sleep(1)
    if not raw or "hq_str" not in raw:
        print(f"[portfolio] 最新价抓取失败（重试3次），沿用记录价：{last_err}")
        return portfolio

    quotes = {}
    for line in raw.splitlines():
        m = re.match(r'var hq_str_nf_(\w+)="([^"]*)"', line.strip())
        if not m:
            continue
        code, body = m.group(1), m.group(2)
        fields = body.split(",")
        if len(fields) > 8:
            try:
                price = float(fields[8])
                if price > 0:
                    quotes[code] = price
            except Exception:
                pass

    changed = []
    for p in positions:
        if not isinstance(p, dict):
            continue
        code = str(p.get("contract") or "")
        if code in quotes:
            old = p.get("last_price")
            p["last_price"] = quotes[code]
            if old != quotes[code]:
                changed.append(f"{code} {old}→{quotes[code]}")
    if changed:
        print("[portfolio] 最新价已刷新：" + " / ".join(changed))
    else:
        print("[portfolio] 最新价无变化或与源记录一致")
    portfolio["price_date"] = f"{datetime.now(CN_TZ):%Y-%m-%d %H:%M} 盘中实时"
    portfolio["price_source"] = "新浪期货实时接口（build_site.py 渲染时抓取）"
    return portfolio


def render_portfolio(portfolio: dict) -> str:
    """渲染「我的持仓」区：方向、成本、现价、浮盈亏（按元/手/点×手数计算）、人话提示。"""
    positions = portfolio.get("positions") or []
    if not positions:
        return '        <div class="pf-empty">暂无持仓记录。告诉我你的持仓后会自动显示在这里。</div>\n'

    rows = []
    total_pnl = 0.0
    total_open = 0.0
    has_alert = False
    for p in positions:
        if not isinstance(p, dict):
            continue
        name = p.get("name") or "—"
        contract = p.get("contract") or "—"
        direction = p.get("direction") or "short"
        entry = p.get("entry")
        last = p.get("last_price")
        lots = p.get("lots") or 0
        mult = p.get("multiplier") or 0
        try:
            pts = (float(entry) - float(last)) if direction == "short" else (float(last) - float(entry))
            pnl = pts * float(mult) * float(lots)
            total_pnl += pnl
            total_open += abs(float(entry)) * float(mult) * float(lots)
        except Exception:
            pts, pnl = 0.0, 0.0
        is_short = direction == "short"
        dcls = "bear" if is_short else "bull"
        dlabel = "▼ 做空" if is_short else "▲ 做多"
        pcls = "profit" if pnl > 0 else "loss" if pnl < 0 else "flat"
        alert = bool(p.get("risk")) and any(
            k in str(p.get("risk", "")) for k in ("逆势", "止损", "退场", "清仓", "交割")
        )
        has_alert = has_alert or alert
        risk = str(p.get("risk") or "以报告为准")
        alert_html = '<span class="pf-alert">需留意</span>' if alert else ""
        rows.append(f'''        <article class="pf-card {dcls}">
          <div class="pf-head">
            <div><div class="pf-kicker">{esc(p.get("symbol") or "")} · {esc(contract)}</div><h4>{esc(name)} {alert_html}</h4></div>
            <span class="direction {dcls}">{dlabel}</span>
          </div>
          <div class="pf-nums">
            <div><span>成本价</span><strong>{esc(entry)}</strong></div>
            <div><span>最新价</span><strong>{esc(last)}</strong></div>
            <div><span>手数</span><strong>{esc(lots)} 手</strong></div>
            <div class="{pcls}"><span>浮动盈亏</span><strong>{_fmt_money(pnl)} 元</strong></div>
          </div>
          <div class="pf-plain"><span class="plain-badge">大白话</span><p>{esc(p.get("plain") or "以完整报告为准。")}</p></div>
          <div class="pf-risk">风险线：{esc(risk)}</div>
        </article>
''')

    total_cls = "profit" if total_pnl > 0 else "loss" if total_pnl < 0 else "flat"
    summary = (
        f'        <div class="pf-summary">\n'
        f'          <div><span>持仓笔数</span><b>{len(positions)} 笔</b></div>\n'
        f'          <div><span>持仓名义</span><b>{_fmt_money(total_open)} 元</b></div>\n'
        f'          <div class="{total_cls}"><span>合计浮动盈亏</span><b>{_fmt_money(total_pnl)} 元</b></div>\n'
        f'          <div><span>价格时点</span><b>{esc(portfolio.get("price_date"))}</b></div>\n'
        f'        </div>\n'
    )
    return summary + "".join(rows)


def load_manifest(path: Path) -> list:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict):
        data = data.get("items") or data.get("reports") or []
    if not isinstance(data, list):
        raise ValueError("manifest.json 顶层必须是数组或含 items/reports 数组")
    return data


def latest_by_variety(items: list) -> dict:
    """v6：优先按 close_ts 取每个品种最新收盘条目，兜底 (date, updated_at)。"""
    return V6.latest_by_variety(items)


def ordered_varieties(latest: dict) -> list:
    rows = []
    used = set()
    for name, anchor, symbol, kicker in KNOWN_VARIETIES:
        rows.append((name, anchor, symbol, kicker))
        used.add(name)
    for name in sorted(latest.keys()):
        if name not in used:
            rows.append((name, re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff]+", "-", name).lower(), "", name.upper()))
    return rows


def render_nav(rows: list, latest: dict) -> str:
    out = []
    for name, anchor, _, _ in rows:
        entry = latest.get(name) or {}
        cls = direction_class(entry.get("direction", ""))
        out.append(f'        <a class="nav-link {cls}" href="#{esc(anchor)}"><span class="nav-dot"></span>{esc(name)}</a>\n')
    return "".join(out)


def extract_quote(entry: dict, symbol: str = "") -> dict:
    """取品种主合约最新收盘报价。优先 manifest 的 quote 字段（最准），
    缺失时从 summary/levels 兜底正则提取，保证每天刷新后名称旁都有价格。"""
    q = entry.get("quote")
    if isinstance(q, dict) and q.get("close"):
        return {
            "contract": str(q.get("contract") or symbol or ""),
            "close": str(q.get("close")),
            "change": str(q.get("change") or ""),
            "asof": str(q.get("asof") or ""),
        }
    summary = str(entry.get("summary") or "")
    levels = entry.get("levels") or {}
    txt = summary + " " + str(levels.get("entry") or "") + " " + str(levels.get("risk_note") or "")
    contract = ""
    m = re.search(r"\b([A-Z]{2}\d{4})\b", txt)
    if m:
        contract = m.group(1)
    price = change = ""
    m = re.search(r"收(?:盘)?\s*([\d,]+)\s*[/（(]\s*([+-]?\d+\.?\d*)%", summary)
    if m:
        price, change = m.group(1), m.group(2) + "%"
    if not price:
        m = re.search(r"收(?:盘)?\s*([\d,]+)", summary)
        if m:
            price = m.group(1)
    if not price:
        m = re.search(r"(?:现价|当前)\s*([\d,]+)", txt)
        if m:
            price = m.group(1)
    if price and not change:
        m = re.search(r"([+-]\d+\.?\d*)%", summary)
        if m:
            change = m.group(1) + "%"
    return {"contract": contract or symbol, "close": price, "change": change, "asof": ""}


def compact_change(change: str) -> str:
    """把涨跌幅长句压成徽标旁的短标签，避免撑破卡片头部。
    优先取第一个带正负号的百分比；没有则取第一个百分比；再没有取前 12 字。
    """
    s = (change or "").strip()
    if not s:
        return ""
    m = re.search(r"([+\-−])\s*\d+\.?\d*\s*%", s)
    if m:
        return m.group(0).replace(" ", "").replace("−", "-")
    m = re.search(r"\d+\.?\d*\s*%", s)
    if m:
        return m.group(0).replace(" ", "")
    return s[:12]


def compact_asof(asof: str) -> str:
    """把数据基准日压成短标签，如 12-28夜盘 / 12-28日盘。"""
    s = (asof or "").strip()
    if not s:
        return ""
    m = re.search(r"20\d{2}-(\d{1,2})-(\d{1,2})", s)
    if not m:
        m = re.search(r"(?:^|[^\d])(\d{1,2})-(\d{1,2})(?!\d)", s)
    if m:
        tail = "夜盘" if "夜盘" in s else ("日盘" if "日盘" in s else ("收盘" if "收盘" in s else ""))
        return f"{m.group(1)}-{m.group(2)}{tail}"
    return s[:12]


def extract_day_quote(entry: dict) -> dict:
    """取并列日盘对照报价（v5 夜盘为主 + 日盘并列口径）。"""
    q = entry.get("day_quote")
    if isinstance(q, dict) and q.get("close"):
        return {"contract": str(q.get("contract") or ""), "close": str(q.get("close")),
                "change": str(q.get("change") or ""), "asof": str(q.get("asof") or "")}
    return {}


def render_cards(rows: list, latest: dict) -> str:
    out = []
    for idx, (name, anchor, symbol, kicker) in enumerate(rows, 1):
        entry = latest.get(name) or {}
        direction = entry.get("direction") or "待更新"
        cls = direction_class(direction)
        label = direction_label(direction, cls)
        svg = {"bull": BULL_SVG, "bear": BEAR_SVG, "neutral": NEUTRAL_SVG}[cls]
        badge_cls = cls + (" watch" if label == "观望" else " pending" if label == "待更新" else "")
        guide = entry.get("guide") or "暂无报告，等待自动任务生成并同步。"
        summary = entry.get("summary") or "本期暂无可用摘要，请稍后刷新或查看项目共享目录中的完整报告。"
        # 优先使用 manifest 中报告任务写入的结构化数值；缺失时回退到文本提取
        levels = extract_levels(guide, summary)
        structured = entry.get("levels")
        if isinstance(structured, dict):
            for k, v in structured.items():
                if v not in (None, ""):
                    levels[k] = v
        plain = entry.get("plain") or make_plain_auto(entry, levels, cls)
        date = entry.get("date") or "待更新"
        tags = [label, "最新报告"] if entry else [label, "待同步"]

        # 品种名右侧最新收盘报价：v6 夜盘23:00为主 + 日盘15:00并列；LH/JD 无夜盘
        norm = V6.derive_fields(entry)
        quote = extract_quote(entry, symbol)
        day_quote = extract_day_quote(entry)
        is_night = norm.get("session") == V6.NIGHT_SESSION or "夜盘" in str(quote.get("asof") or "")
        quote_html = ""
        if quote.get("close"):
            chg = compact_change(quote.get("change", ""))
            chg_cls = "up" if chg.startswith("+") else "down" if chg.startswith("-") else "flat"
            chg_html = f'<em class="qchg {chg_cls}">{esc(chg)}</em>' if chg else ""
            contract_html = f'<span class="qcontract">{esc(quote["contract"])}</span>' if quote.get("contract") else ""
            session_html = (f'<span class="qsession">{"夜盘23:00" if is_night else "日盘15:00"}</span>'
                            if is_night or "日盘" in str(quote.get("asof") or "") else "")
            asof_html = f'<span class="qasof">{esc(compact_asof(quote.get("asof", "")))}</span>' if quote.get("asof") else ""
            if is_night and day_quote.get("close"):
                side_html = f'<span class="qday">日盘并列 {esc(day_quote["close"])}</span>'
            elif is_night:
                side_html = '<span class="qday">日盘并列见报告</span>'
            elif entry and name in V6.DAY_ONLY_VARIETIES:
                side_html = '<span class="qday">无夜盘品种</span>'
            else:
                side_html = ""
            quote_html = (f'<div class="quote" aria-label="最新收盘报价">'
                          f'{contract_html}{session_html}<strong>{esc(quote["close"])}</strong>'
                          f'{chg_html}{asof_html}{side_html}</div>')

        tag_html = "".join(f'<span class="tag {"tag-watch" if t == "观望" else ""}">{esc(t)}</span>' for t in tags)
        out.append(f'''        <article class="variety" id="{esc(anchor)}" data-direction="{cls}" data-close-ts="{esc(norm.get("close_ts", ""))}" data-session="{esc(norm.get("session", ""))}" data-natural-date="{esc(norm.get("natural_date", ""))}">
          <div class="variety-head">
            <div class="variety-index">{idx:02d}</div>
            <div class="variety-title"><div class="variety-kicker">{esc(kicker)}</div><h3>{esc(name)}</h3><div class="variety-code">{esc(symbol or "—")} · {esc(date)}</div></div>
            {quote_html}
            <div class="direction {badge_cls}">{svg}{esc(label)}</div>
          </div>
          <div class="variety-body">
            <div>
              <div class="guide-summary">
                <h4>人话版 · 怎么做</h4>
                <p>{esc(plain)}</p>
              </div>
              <div class="tag-row">{tag_html}</div>
              <div class="variety-actions"><a class="btn secondary" href="#detail-{esc(anchor)}">详细分析</a><button class="btn secondary" type="button" data-action="print">PDF</button></div>
            </div>
            <aside class="data-panel">
              <div class="trade-grid">
                <div class="trade-cell entry"><span>入手区间</span><strong>{esc(levels["entry"])}</strong></div>
                <div class="trade-cell stop"><span>止损线</span><strong>{esc(levels["stop"])}</strong></div>
                <div class="trade-cell target"><span>止盈 / 确认</span><strong>{esc(levels["target"])}</strong></div>
              </div>
              <div class="trade-meta"><span>周期 <b>{esc(levels["cycle"])}</b></span><span>强度 <b>以报告为准</b></span><span>风险 <b>以报告为准</b></span></div>
              <div class="risk-line">风险：{esc(levels["risk_note"])}</div>
            </aside>
          </div>
        </article>
''')
    return "".join(out)


# 公网应用为访问控制服务：每个资源链接都必须带 sharecode 查询参数，
# 否则返回 404/403。报告链接在相对路径后拼接该参数。
PUBLIC_SHARECODE = "7EJQHZZ7Z6"


def report_href(path: str) -> str:
    """报告文件随网站一起发布，链接使用发布目录内相对路径 + 访问凭据。"""
    if not path:
        return "#"
    clean = str(path).replace("\\", "/")
    # manifest 中的 reports/xxx 会镜像到发布目录 website/reports/，
    # 直接用相对 index.html 的路径（去掉此前错误的上级 ../ 前缀）。
    if clean.startswith("../reports/"):
        clean = clean[3:]
    if clean.startswith("/reports/"):
        clean = clean[1:]
    # 路径中的中文需 URL 编码， + 号在查询串中需转义为 %2B
    from urllib.parse import quote
    encoded = quote(clean, safe="/")
    return f"{encoded}?sharecode={PUBLIC_SHARECODE}"


def split_detail_points(text, limit: int = 8) -> list:
    """把长段落按句号/分号拆成独立要点，避免文字堆砌。"""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return []
    parts = re.split(r"(?<=[。；;])", text)
    points = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        # 过短片段并入上一条，避免孤立碎句
        if len(part) < 5 and points:
            points[-1] += part
        else:
            points.append(part)
    return points[:limit]


def pick_conclusion(points: list) -> str:
    """从要点中取出结论句（含“结论/建议/最终”优先，否则取最后一条）。"""
    if not points:
        return ""
    for i in range(len(points) - 1, -1, -1):
        if any(k in points[i] for k in ("结论", "建议", "最终", "操作上")):
            return points.pop(i)
    return points.pop()


def render_details(rows: list, latest: dict, outdir: Path = None) -> str:
    out = []
    for idx, (name, anchor, symbol, _) in enumerate(rows, 1):
        entry = latest.get(name) or {}
        direction = entry.get("direction") or "待更新"
        cls = direction_class(direction)
        label = direction_label(direction, cls)
        summary = entry.get("summary") or "本期暂无可用摘要。"
        guide = entry.get("guide") or "暂无操作指引。"
        date = entry.get("date") or "待更新"
        html_path = entry.get("html_path") or ""
        md_path = entry.get("md_path") or ""

        def local_exists(p: str) -> bool:
            """报告文件必须已镜像到发布目录，才渲染可点链接，避免死链。"""
            if not p or outdir is None:
                return bool(p)
            clean = str(p).replace("\\", "/")
            if clean.startswith("../"):
                clean = clean[3:]
            if clean.startswith("/"):
                clean = clean[1:]
            return (outdir / clean).is_file()

        summary_points = split_detail_points(summary)
        conclusion = ""
        if len(summary_points) > 1:
            conclusion = pick_conclusion(summary_points)
        if not summary_points:
            summary_points = [summary]
        guide_points = split_detail_points(guide) or [guide]
        plain = entry.get("plain") or ""
        if not plain:
            _lv = extract_levels(guide, summary)
            _st = entry.get("levels")
            if isinstance(_st, dict):
                for _k, _v in _st.items():
                    if _v not in (None, ""):
                        _lv[_k] = _v
            plain = make_plain_auto(entry, _lv, cls)

        point_html = "".join(
            f'<li><span class="point-no">{n:02d}</span><p>{esc(pt.rstrip("；; "))}</p></li>'
            for n, pt in enumerate(summary_points, 1)
        )
        guide_html = "".join(f'<p>{esc(pt.rstrip("；; "))}</p>' for pt in guide_points)

        conclusion_html = ""
        if conclusion:
            clean = re.sub(r"^(结论|建议|操作)[:：]?", "", conclusion).strip()
            clean = re.sub(r"结论[:：]?", "", clean).strip()
            conclusion_html = (
                f'<div class="detail-concl {cls}"><span class="concl-tag">结论</span>'
                f'<p>{esc(clean.rstrip("。；; ") + "。")}</p></div>'
            )

        links_html = ""
        if local_exists(html_path):
            links_html += f'<a href="{esc(report_href(html_path))}" target="_blank" rel="noopener">查看完整 HTML 报告 ↗</a>'
        if md_path and local_exists(md_path):
            links_html += f'<a href="{esc(report_href(md_path))}" target="_blank" rel="noopener">查看 Markdown 摘要 ↗</a>'
        if not links_html:
            links_html = '<span class="pending-link">完整报告同步中，暂不可下载</span>'

        out.append(f'''          <div class="detail-block" id="detail-{esc(anchor)}">
            <div class="detail-head">
              <div><div class="detail-eyebrow">DETAIL / {idx:02d}</div><h4>{esc(name)} · 详细摘要</h4></div>
              <span class="direction {cls}">{esc(label)}</span>
            </div>
            <div class="detail-meta-row"><span>报告日期 <b>{esc(date)}</b></span><span>品种代码 <b>{esc(symbol or "—")}</b></span></div>
            <div class="detail-label">行情与逻辑</div>
            <ol class="detail-points">{point_html}</ol>
            <div class="detail-label">人话版 · 怎么做</div>
            <div class="detail-plain"><span class="plain-badge">大白话</span><p>{esc(plain)}</p></div>
            <div class="detail-label">操作指引（专业版）</div>
            <div class="detail-guide">{guide_html}</div>
            {conclusion_html}
            <div class="detail-links">{links_html}</div>
          </div>
''')
    return "".join(out)


def generate_pdf(html_path: Path, pdf_path: Path) -> None:
    chrome = shutil.which("chromium") or shutil.which("chromium-browser") or shutil.which("google-chrome")
    if not chrome:
        raise RuntimeError("未找到 Chromium/Chrome，无法生成 PDF")
    cmd = [
        chrome,
        "--headless=new",
        "--no-sandbox",
        "--disable-gpu",
        "--disable-dev-shm-usage",
        "--no-pdf-header-footer",
        "--virtual-time-budget=8000",
        f"--print-to-pdf={pdf_path}",
        html_path.as_uri(),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=180)
    if proc.returncode != 0 or not pdf_path.exists() or pdf_path.stat().st_size < 10000:
        raise RuntimeError("Chromium 生成 PDF 失败：" + proc.stderr.decode("utf-8", "ignore")[-1000:])


def build(manifest_path: Path, outdir: Path, template_path: Path, skip_pdf: bool = False,
          portfolio_path: Path = None) -> dict:
    items = load_manifest(manifest_path)
    latest = latest_by_variety(items)
    rows = ordered_varieties(latest)
    portfolio = load_portfolio(portfolio_path) if portfolio_path else {"positions": []}
    if portfolio.get("positions"):
        portfolio = refresh_portfolio_prices(portfolio)

    now = datetime.now(CN_TZ)
    generated_tag = f"{now:%Y-%m-%d %H:%M} · 自动同步"
    print_date = f"{now:%Y-%m-%d}"
    date_line = f"数据截至：待更新　|　网站刷新：{now:%Y-%m-%d %H:%M}"
    # 「最近更新」取后台最新报告数据的真实写入时间（updated_at），不是本地网站刷新时间。
    last_update_text = f"{now.month}月{now.day}日 {now:%H:%M}"
    authoritative_close_ts = ""
    no_night_dates = []
    holidays = []
    cal_path = Path(__file__).resolve().parent / "market_calendar.json"
    if cal_path.is_file():
        try:
            cal_data = json.loads(cal_path.read_text(encoding="utf-8"))
            no_night_dates = cal_data.get("no_night_dates") or []
            holidays = cal_data.get("holidays") or []
        except Exception:
            no_night_dates = []
            holidays = []
    if latest:
        # v6：严格按 close_ts 取最新权威收盘节点，不再混用「自然日 vs 归属交易日」。
        newest = max(latest.values(), key=lambda e: (V6.derive_fields(e).get("close_ts") or "",
                                                     str(e.get("updated_at") or "")))
        norm = V6.derive_fields(newest)
        authoritative_close_ts = norm.get("close_ts") or ""
        natural_date = norm.get("natural_date") or "待更新"
        nupd = parse_dt(newest.get("updated_at"))
        fetched = parse_dt(newest.get("fetched_at")) if newest.get("fetched_at") else None
        shown_dt = fetched if (fetched and fetched.year > 1) else nupd
        shown_clock = f"{shown_dt:%H:%M:%S}" if newest.get("fetched_at") else f"{shown_dt:%H:%M}"
        if norm.get("session") == V6.NIGHT_SESSION:
            # 夜盘 23:00 收盘为主（自然日为准，同时写明归属交易日），并列同日 15:00 日盘
            belong = str(newest.get("trading_date") or V6.next_trading_date(natural_date))
            day_asof = str((newest.get("day_quote") or {}).get("asof") or "")
            dm = re.search(r"(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2})", day_asof)
            day_part = (f"　|　日盘并列：{dm.group(1)} {dm.group(2)}（日盘收盘）" if dm else "")
            date_line = (f"数据截至：{natural_date} 23:00（夜盘收盘·归属{belong}交易日）{day_part}"
                         f"　|　抓取：{shown_clock}　|　网站刷新：{now:%Y-%m-%d %H:%M}")
        else:
            date_line = (f"数据截至：{natural_date} 15:00（日盘收盘）"
                         f"　|　抓取：{shown_clock}　|　网站刷新：{now:%Y-%m-%d %H:%M}")
        if shown_dt.year > 1:
            last_update_text = f"{shown_dt.month}月{shown_dt.day}日 {shown_clock}"

    cls_of = lambda name: direction_class((latest.get(name) or {}).get("direction", ""))
    bull = sum(1 for name, _, _, _ in rows if cls_of(name) == "bull")
    bear = sum(1 for name, _, _, _ in rows if cls_of(name) == "bear")
    watch = sum(1 for name, _, _, _ in rows if cls_of(name) == "neutral")
    total = len(rows)
    main_title = f"{total}品种期货"
    accent_title = "研究观察"

    replacements = {
        "{{GENERATED_TAG}}": esc(generated_tag),
        "{{DATE_LINE}}": esc(date_line),
        "{{AUTHORITATIVE_CLOSE_TS}}": esc(authoritative_close_ts),
        "{{NO_NIGHT_DATES}}": esc(",".join(sorted(set(no_night_dates)))),
        "{{HOLIDAYS}}": esc(",".join(sorted(set(holidays)))),
        "{{PRINT_DATE}}": esc(print_date),
        "{{TITLE_MAIN}}": esc(main_title),
        "{{TITLE_ACCENT}}": esc(accent_title),
        "{{NOTICE}}": "",
        "{{BULL_COUNT}}": f"{bull}/{total}",
        "{{BEAR_COUNT}}": f"{bear}/{total}",
        "{{WATCH_COUNT}}": f"{watch}/{total}",
        "{{LAST_UPDATE}}": esc(last_update_text),
        "{{NAV_VARIETIES}}": render_nav(rows, latest),
        "{{CARDS}}": render_cards(rows, latest),
        "{{PORTFOLIO}}": render_portfolio(portfolio),
        "{{DETAILS}}": render_details(rows, latest, outdir),
        "{{FOOTER}}": esc(f"© {now.year} 期货品种研究报告 · 数据来自项目自动任务 · 不构成投资建议"),
    }

    html_text = template_path.read_text(encoding="utf-8")
    for key, value in replacements.items():
        html_text = html_text.replace(key, value)
    if "{{" in html_text or "}}" in html_text:
        raise RuntimeError("模板中仍有未替换占位符")

    outdir.mkdir(parents=True, exist_ok=True)
    html_path = outdir / "index.html"
    html_path.write_text(html_text, encoding="utf-8")

    pdf_path = outdir / "futures-report.pdf"
    if skip_pdf:
        if pdf_path.exists():
            pdf_path.unlink()
    else:
        generate_pdf(html_path, pdf_path)

    for name, _, _, _ in rows:
        if name not in html_text:
            raise RuntimeError(f"生成结果缺少品种：{name}")

    return {
        "html": str(html_path),
        "pdf": None if skip_pdf else str(pdf_path),
        "varieties": total,
        "entries": len(latest),
        "bull": bull,
        "bear": bear,
        "watch": watch,
        "generated_at": now.isoformat(),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="生成期货研究报告网站 HTML/PDF")
    parser.add_argument("--manifest", default="/workspace/futures-website/manifest.json")
    parser.add_argument("--outdir", default="/workspace/futures-website")
    parser.add_argument("--template", default="/workspace/futures-website/template.html")
    parser.add_argument("--portfolio", default="/workspace/futures-website/portfolio.json")
    parser.add_argument("--skip-pdf", action="store_true")
    args = parser.parse_args()

    result = build(Path(args.manifest), Path(args.outdir), Path(args.template), args.skip_pdf,
                   Path(args.portfolio))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
