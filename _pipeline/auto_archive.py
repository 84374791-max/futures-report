#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键存档：抓取新浪期货日线原始数据 → 按统一规则命名 → 落本地 → 更新 README。

用法：
    python3.11 auto_archive.py                 # 自动抓当天交易日、六品种当前合约
    python3.11 auto_archive.py --date 2026-12-18        # 指定交易日
    python3.11 auto_archive.py --date 2026-12-18 --all  # 抓全部历史日线（长历史存档）

产出：
  - /workspace/Workbuddy数据/新浪期货日线_<内容>_抓取YYYYMMDD.json
  - 自动更新该目录 README_数据说明.md 的文件清单
  - 标准输出打印一段「待上传清单」，供调用方（自动任务）据此上传网盘。

说明：本脚本只负责本地抓取与落盘；网盘上传需由调用方用 MCP file_upload 工具完成
（申请票据→curl PUT→落库），纯脚本无法直接调用 MCP，故上传步骤留在任务 prompt。
"""
import argparse
import datetime as dt
import json
import os
import time
from pathlib import Path

import requests

ROOT = Path('/workspace/futures-website')
ARCHIVE = Path('/workspace/Workbuddy数据')
MANIFEST = ROOT / 'manifest.json'
README = ARCHIVE / 'README_数据说明.md'
URL = 'https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_t=/InnerFuturesNewService.getDailyKLine'
HEADERS = {'Referer': 'https://finance.sina.com.cn'}
TZ = dt.timezone(dt.timedelta(hours=8))


def beijing_now():
    return dt.datetime.now(TZ)


# manifest 缺失时的兜底合约（跟随当前主力，换月时以 manifest 优先；仅应急用）
FALLBACK_CONTRACTS = {
    '焦煤': 'JM2705', '棕榈油': 'P2705', '鸡蛋': 'JD2706',
    '生猪': 'LH2705', '沥青': 'BU2704', '螺纹钢': 'RB2705',
}


def current_contracts():
    """从 manifest 取每个品种最新条目的 quote.contract，自动跟随换月；缺失时用兜底。"""
    if not MANIFEST.exists():
        print('WARN: manifest 缺失，使用兜底合约')
        return dict(FALLBACK_CONTRACTS)
    try:
        m = json.load(open(MANIFEST, encoding='utf-8'))
        items = m if isinstance(m, list) else m.get('items', m.get('reports', []))
        latest = {}
        for it in items:
            n = it.get('name') or it.get('variety')
            d = it.get('date', '')
            if n and d and (n not in latest or d > latest[n]['date']):
                latest[n] = it
        out = {}
        for n, it in sorted(latest.items()):
            c = (it.get('quote') or {}).get('contract')
            if c:
                out[n] = c
        if len(out) >= 6:
            return out
        print('WARN: manifest 合约不足6个，合并兜底')
        merged = dict(FALLBACK_CONTRACTS)
        merged.update(out)
        return merged
    except Exception as e:
        print(f'WARN: 读取 manifest 失败({e!r})，使用兜底合约')
        return dict(FALLBACK_CONTRACTS)


def fetch_one(sym, want_date=None, all_history=False):
    """抓单个合约日线。want_date 指定则只留当天；all_history 则全部返回。"""
    for attempt in range(3):
        try:
            r = requests.get(URL, params={'symbol': sym}, timeout=25, headers=HEADERS)
            txt = r.text
            body = txt[txt.find('(') + 1: txt.rfind(')')]
            data = json.loads(body)
            if all_history:
                rows = data
            elif want_date:
                rows = [x for x in data if x['d'] == want_date]
            else:
                rows = data[-1:]  # 未指定日期时取最后一根日线
            return rows
        except Exception as e:
            print(f'  {sym} 抓取失败({attempt+1}/3): {e!r}')
            if attempt == 2:
                raise
            time.sleep(1.5)


def ensure_readme():
    """README 不存在时创建一个带标准骨架的空模板（自动任务环境可能只有数据文件夹）。"""
    if README.exists():
        return
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    header = (
        '# Workbuddy 数据（从网上抓取的原始数据）\n\n'
        '本文件夹存放 WorkBuddy 从公开数据源抓取的**原始行情数据**，由自动任务抓取后上传，'
        '供你同步到电脑的 `D:\\生活@life\\期货\\Workbuddy数据`。\n\n'
        '## 文件清单\n\n'
        '## 数据来源与口径\n\n'
        '- 数据源：新浪财经期货日线接口 `InnerFuturesNewService.getDailyKLine`\n'
        '- 字段：`d` 日期 / `o` 开 / `h` 高 / `l` 低 / `c` 收 / `v` 成交量 / `p` 持仓 / `s` 结算\n'
        '- 命名：`新浪期货日线_<内容>_抓取YYYYMMDD.json`；YYYYMMDD = 数据交易日\n\n'
        '## 说明\n\n'
        '- 这些是**原始抓取数据**，未经人工修改；报告里的分析结论是另一层加工产物。\n'
        '- 每日自动任务在交易日收盘后抓取当天数据、按规则命名、上传本文件夹并更新此清单。\n'
        '- 非交易日无数据，任务静默跳过，不产生空文件。\n'
    )
    README.write_text(header, encoding='utf-8')


def update_readme(fname, size, date_str):
    """在 README 的「## 文件清单」段追加一行（同名则跳过，幂等）。"""
    ensure_readme()
    txt = README.read_text(encoding='utf-8')
    if fname in txt:
        return
    line = f'- `{fname}` — {size:,} 字节，抓取日期 {date_str}'
    marker = '## 文件清单\n'
    idx = txt.find(marker)
    if idx < 0:
        return
    insert = idx + len(marker)
    txt = txt[:insert] + '\n' + line + txt[insert:]
    README.write_text(txt, encoding='utf-8')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--date', help='交易日 YYYY-MM-DD，默认今天（北京时间）')
    ap.add_argument('--all', action='store_true', help='抓全部历史日线（长历史存档）')
    ap.add_argument('--label', help='自定义内容标签，默认按当日/全历史自动命名')
    args = ap.parse_args()

    date_str = args.date or beijing_now().strftime('%Y-%m-%d')
    ymd = date_str.replace('-', '')
    contracts = current_contracts()
    if not contracts:
        print('ERROR: manifest 中未找到任何合约，无法抓取')
        return 1

    print(f'交易日: {date_str} | 合约: {list(contracts.values())} | 模式: {"全历史" if args.all else "当日"}')
    out = {}
    for name, sym in contracts.items():
        rows = fetch_one(sym, want_date=None if args.all else date_str, all_history=args.all)
        out[sym] = rows
        print(f'  {name} {sym}: {len(rows)} 条')

    # 非交易日守卫：当日模式下若所有合约都没有当天数据，判定为非交易日，静默跳过，不落空文件
    if not args.all and all(len(v) == 0 for v in out.values()):
        print(f'SKIP_NON_TRADING_DAY: {date_str} 六品种均无当日日线，判定非交易日，跳过存档')
        print('UPLOAD_LIST=' + json.dumps({'dir_id': 'amiPrgtSwjbu', 'files': [], 'also_update': []}, ensure_ascii=False))
        return 0

    label = args.label or ('六品种长历史原始' if args.all else '六品种当日原始')
    fname = f'新浪期货日线_{label}_抓取{ymd}.json'
    ARCHIVE.mkdir(parents=True, exist_ok=True)
    fpath = ARCHIVE / fname
    json.dump(out, open(fpath, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    size = fpath.stat().st_size
    update_readme(fname, size, date_str)
    print(f'\n已落盘: {fpath} ({size:,} 字节)')
    print('README 已更新:', fname in README.read_text(encoding='utf-8') if README.exists() else '无README')
    # 供调用方解析的待上传清单
    print('UPLOAD_LIST=' + json.dumps({
        'dir_id': 'amiPrgtSwjbu',
        'dir_name': 'Workbuddy数据',
        'files': [{'name': fname, 'path': str(fpath), 'size': size}],
        'also_update': [{'name': README.name, 'path': str(README), 'size': README.stat().st_size}] if README.exists() else []
    }, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
