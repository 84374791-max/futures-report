#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""v6 数据新鲜度四遍一致性校验（只用 close_ts 对齐）。

第一遍（源头）：扫描 reports/<品种>/ 下报告文件，按 v6 批次后缀推导每个品种
                最大 close_ts，与 manifest 最新条目的 close_ts 对账——检测「报告已生成但没进索引」。
第二遍（展示）：解析 index.html 各品种卡片 data-close-ts，与 manifest close_ts 对账
                ——检测「索引写了但页面渲染用了旧数据」。
第三遍（数字格）：检查每个品种卡片「入手区间/止损线/止盈」三个数字格不得为 — 或空。
第四遍（顶部数据截至）：按 v6 expected_state 推导当前已过的最新收盘节点 close_ts，
                校验首页顶部「数据截至」、meta fr-close-ts 与各品种最新 close_ts 均与权威节点一致；
                含节假日前夜无夜盘豁免（market_calendar.json 的 no_night_dates）。
任一不一致打印 FAIL 并以退出码 2 结束，禁止声称已更新。
"""
import argparse
import json
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import v6_rules as V6

VARIETIES = [
    ("生猪", "hog", "LH"),
    ("鸡蛋", "egg", "JD"),
    ("棕榈油", "palm", "P"),
    ("焦煤", "coal", "JM"),
    ("沥青", "bitumen", "BU"),
    ("螺纹钢", "rebar", "RB"),
]


def file_close_ts(name: str) -> str:
    """从报告文件名推导 close_ts（v6 批次后缀优先，兼容 v5/v4 旧命名）。"""
    m = re.search(r"_(20\d{2})(\d{2})(\d{2})_(日盘收盘版|夜盘收盘版)", name)
    if m:
        natural = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        return f"{natural}T{'23' if m.group(4).startswith('夜盘') else '15'}:00:00+08:00"
    m = re.search(r"_(20\d{2})(\d{2})(\d{2})_夜盘版", name)
    if m:
        # v5 旧命名：文件名日期为归属交易日，夜盘自然日为前一日
        natural = (datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                   - timedelta(days=1)).strftime("%Y-%m-%d")
        return f"{natural}T23:00:00+08:00"
    m = re.search(r"(20\d{2})(\d{2})(\d{2})", name)
    if m:
        natural = f"{m.group(1)}-{m.group(2)}-{m.group(3)}"
        return f"{natural}T15:00:00+08:00"
    return ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default="/workspace/futures-website")
    ap.add_argument("--source-dates", default="")
    ap.add_argument("--now", default="", help="可选：指定校验基准北京时间 ISO，用于离线测试")
    args = ap.parse_args()

    root = Path(args.root)
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    html = (root / "index.html").read_text(encoding="utf-8")
    cal = root / "market_calendar.json"
    cal_data = json.loads(cal.read_text(encoding="utf-8")) if cal.is_file() else {}
    no_night = cal_data.get("no_night_dates") or []
    holidays = cal_data.get("holidays") or []
    now = V6.parse_close_ts(args.now) if args.now else datetime.now(V6.CN_TZ)
    expected = V6.expected_state(now, no_night, holidays)

    source_dates = {}
    if args.source_dates:
        source_dates = json.loads(Path(args.source_dates).read_text(encoding="utf-8"))

    latest = V6.latest_by_variety(manifest)
    ok = True
    rows = []
    for name, anchor, symbol in VARIETIES:
        folder = root / "reports" / name
        files = list(folder.glob("*.html")) if folder.exists() else []
        src_ts = max((file_close_ts(f.name) for f in files), default="") or "无文件"

        m = re.search(rf'id="{anchor}"', html)
        shown = "未找到卡片"
        if m:
            seg = html[m.start():m.start() + 600]
            sm = re.search(r'data-close-ts="([^"]*)"', seg)
            if sm:
                shown = sm.group(1)

        cells = "全空"
        if m:
            card = html[m.start():m.start() + 2500]
            found = re.findall(
                r'class="trade-cell (?:entry|stop|target)"><span>[^<]*</span><strong>(.*?)</strong>',
                card,
            )
            vals = [v.strip() for v in found[:3]]
            missing = [v for v in vals if v in ("", "—", "-")]
            cells = "OK" if (len(vals) >= 3 and not missing) else "FAIL"
        elif shown != "未找到卡片":
            cells = "FAIL"

        mf_ts = V6.derive_fields(latest.get(name) or {}).get("close_ts") or "无条目"
        want = expected["per_variety"][name]
        p1 = "OK" if src_ts == mf_ts else "FAIL"
        p2 = "OK" if shown == mf_ts else "FAIL"
        p3 = "—"
        if name in source_dates:
            p3 = "OK" if source_dates[name] == mf_ts[:10] else "FAIL"
        p4 = cells
        # 保守窗口下允许已提前发布更新版（数据 ≥ 权威节点即通过），过期则 FAIL
        p5 = "OK" if mf_ts >= want else "FAIL"
        if "FAIL" in (p1, p2, p3, p4, p5):
            ok = False
        rows.append((name, src_ts, mf_ts, shown, p1, p2, p3, p4, p5))

    # 第四遍：顶部「数据截至」、meta fr-close-ts 与预期权威 close_ts 一致
    dateline_ts = V6.parse_dateline_close_ts(html)
    mm = re.search(r'<meta name="fr-close-ts" content="([^"]*)"', html)
    meta_ts = mm.group(1) if mm else "未找到"
    p6 = "OK" if dateline_ts >= expected["authoritative"] else "FAIL"
    p7 = "OK" if meta_ts >= expected["authoritative"] else "FAIL"
    if "FAIL" in (p6, p7):
        ok = False

    w = [8, 25, 25, 25, 7, 7, 7, 9, 9]
    head = ["品种", "文件源头", "manifest", "首页展示", "一遍", "二遍", "三遍", "数字格", "权威"]
    print("".join(f"{h:<{x}}" for h, x in zip(head, w)))
    print("-" * 112)
    for r in rows:
        print("".join(f"{str(v):<{x}}" for v, x in zip(r, w)))
    extra = "（该夜无夜盘豁免，保持日盘15:00）" if expected["night_suppressed"] else ""
    print(f"\n第四遍（顶部数据截至）：{dateline_ts or '未找到'} / meta {meta_ts} / 最小应有权威 {expected['authoritative']}{extra}"
          f" [后端目标：日盘19:00 / 夜盘次日06:15；前端红条宽限：20:15 / 次日08:15]"
          f" → {'OK' if p6 == 'OK' and p7 == 'OK' else 'FAIL'}")

    print()
    if ok:
        print("✅ 四遍确认通过：文件源头、manifest、首页展示、数字格与顶部 close_ts 全部对齐最新权威收盘节点。")
        return 0
    print("❌ 确认失败：存在 close_ts 不一致、数字格为空或顶部节点倒退，禁止声称已更新；请检查漏同步/漏写索引/渲染旧数据/缺levels点位/build_site.py 是否 v6。")
    return 2


if __name__ == "__main__":
    sys.exit(main())
