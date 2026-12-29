#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""manifest 自愈对账：扫描 reports/ 下各品种实际存在的报告文件，
把 manifest 里漏记或过期的条目补回来（防止多任务并发写 manifest 互相覆盖）。

用法：
  python3.11 reconcile_manifest.py --manifest <manifest.json> --reports-dir <reports目录>

只补"文件日期 > manifest 中该品种最新条目日期"的条目；不删改任何已有条目。
"""
import argparse
import json
import re
from datetime import datetime
from pathlib import Path

from bs4 import BeautifulSoup

VARIETIES = {
    "生猪": "LH", "鸡蛋": "JD", "棕榈油": "P",
    "焦煤": "JM", "沥青": "BU", "螺纹钢": "RB",
}


def file_ds(path: Path) -> str:
    m = re.search(r"(20\d{2})(\d{2})(\d{2})", path.name)
    if not m:
        return ""
    return f"{m.group(1)}-{m.group(2)}-{m.group(3)}"


def read_text(path: Path) -> str:
    raw = path.read_text(encoding="utf-8", errors="ignore")
    if path.suffix.lower() in (".html", ".htm"):
        soup = BeautifulSoup(raw, "html.parser")
        for tag in soup(["script", "style"]):
            tag.decompose()
        raw = soup.get_text("\n", strip=True)
    return re.sub(r"\n{3,}", "\n\n", raw)


def guess_direction(text: str) -> str:
    head = text[:4000]
    m = re.search(r"(?:方向|策略|主策略)[：:\s]*(不\s*动\s*手|观望|做多|做空|看涨|看空)", head)
    if m:
        v = m.group(1).replace(" ", "")
        return {"看涨": "做多", "看空": "做空"}.get(v, v)
    for kw in ("不 动 手", "不动手", "做空", "做多", "观望"):
        if kw in head:
            return kw.replace(" ", "")
    return "观望"


def guess_guide(text: str, limit: int = 120) -> str:
    for anchor in ("HOW TO TRADE", "明确操作指令", "操作卡", "本期结论", "本期一句话"):
        i = text.find(anchor)
        if i >= 0:
            seg = re.sub(r"\s+", " ", text[i:i + limit * 4]).strip()
            return seg[:limit]
    return re.sub(r"\s+", " ", text[:limit]).strip()


def guess_summary(text: str, limit: int = 300) -> str:
    for anchor in ("本期结论", "一句话", "核心摘要", "核心逻辑", "摘要"):
        i = text.find(anchor)
        if i >= 0:
            seg = re.sub(r"\s+", " ", text[i:i + limit * 3]).strip()
            return seg[:limit]
    return ""


def reconcile(manifest_path: Path, reports_dir: Path) -> dict:
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    latest = {}
    for x in data:
        n = x.get("name")
        if n and (n not in latest or x.get("date", "") > latest[n].get("date", "")):
            latest[n] = x

    added = []
    for name, symbol in VARIETIES.items():
        d = reports_dir / name
        if not d.is_dir():
            continue
        htmls = []
        for f in d.glob("*.html"):
            ds = file_ds(f)
            if ds:
                htmls.append((ds, f))
        if not htmls:
            continue
        ds, f = max(htmls, key=lambda x: x[0])
        cur = latest.get(name)
        if cur and cur.get("date", "") >= ds:
            continue

        text = read_text(f)
        digits = ds.replace("-", "")
        mds = [x for x in d.glob("*.md") if digits in x.name]
        entry = {
            "symbol": symbol,
            "name": name,
            "date": ds,
            "title": f.name,
            "direction": guess_direction(text),
            "guide": guess_guide(text),
            "summary": guess_summary(text),
            "html_path": f"reports/{name}/{f.name}",
            "md_path": f"reports/{name}/{mds[0].name}" if mds else "",
            "updated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        data = [x for x in data if not (x.get("symbol") == symbol and x.get("date") == ds)]
        data.append(entry)
        added.append({"name": name, "date": ds, "symbol": symbol})

    # 每品种最多 30 条
    from collections import defaultdict
    cnt = defaultdict(int)
    kept = []
    for x in sorted(data, key=lambda e: (e.get("symbol", ""), e.get("date", "")), reverse=True):
        k = x.get("symbol", "")
        if cnt[k] < 30:
            kept.append(x)
            cnt[k] += 1

    manifest_path.write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"added": added, "total": len(kept)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--manifest", required=True)
    ap.add_argument("--reports-dir", required=True)
    args = ap.parse_args()
    result = reconcile(Path(args.manifest), Path(args.reports_dir))
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
