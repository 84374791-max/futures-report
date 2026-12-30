#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""v6 收盘取数轮询等待脚本（解决新浪接口落库延迟）。

日盘模式（--mode day）：
  getDailyKLine + hq.sinajs.cn/list=nf_<合约>；
  若最新日线 d != 当天交易日或关键字段缺失，每 60 秒重试一次，最多 12 分钟；
  仍未出齐时，允许用 15:00 后已定格的 hq 快照兜底（校验日期=当天、时间戳≥15:00:00）。

夜盘模式（--mode night）：
  getFewMinLine(5/15/30/60 分钟线交叉核对) + hq 实时定格快照；
  若最后一根 23:00 收盘 K 线未落库，每 60 秒重试一次，最多 10 分钟；
  若当晚 21:00 后无任何夜盘成交（节假日前夜无夜盘），输出 NO_NIGHT_SESSION，
  并把当日记入 market_calendar.json 的 no_night_dates，正常静默退出（码 0）。

输出：JSON（--out 可指定落盘路径）。所有数据来自新浪真实接口，不补造字段。
"""
import argparse
import json
import re
import sys
import time
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import v6_rules as V6

ROOT = Path(__file__).resolve().parent
CONTRACTS = {
    'LH2705': '生猪', 'JD2706': '鸡蛋', 'P2705': '棕榈油',
    'JM2705': '焦煤', 'BU2704': '沥青', 'RB2705': '螺纹钢',
}
DAILY_API = 'https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_d=/InnerFuturesNewService.getDailyKLine?symbol={sym}'
MIN_API = 'https://stock2.finance.sina.com.cn/futures/api/jsonp.php/var%20_m=/InnerFuturesNewService.getFewMinLine?symbol={sym}&type={typ}'
HQ_API = 'https://hq.sinajs.cn/list=' + ','.join('nf_' + s for s in CONTRACTS)


def fetch_text(url, timeout=15):
    req = urllib.request.Request(url, headers={
        'Referer': 'https://finance.sina.com.cn/',
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': '*/*',
    })
    return urllib.request.urlopen(req, timeout=timeout).read().decode('gbk', 'ignore')


def fetch_jsonp(url):
    txt = fetch_text(url)
    m = re.search(r'\((\[.*\])\)', txt, re.S)
    return json.loads(m.group(1)) if m else []


def parse_hq():
    txt = fetch_text(HQ_API)
    out = {}
    for line in txt.strip().split('\n'):
        m = re.search(r'hq_str_nf_([A-Z]{1,2}\d{4})="([^"]*)"', line)
        if not m:
            continue
        sym, body = m.group(1), m.group(2).split(',')
        if len(body) < 16:
            continue
        # hq 字段：名称,时间(HHMMSS),开,高,低,收,买,卖,最新,结算,昨结,买量,卖量,持仓,成交,交易所,品种,日期
        def f(i):
            try:
                return float(body[i])
            except Exception:
                return None
        out[sym] = {
            'clock': body[1], 'open': f(2), 'high': f(3), 'low': f(4),
            'close': f(5), 'last': f(8), 'settle': f(9), 'prev_settle': f(10),
            'oi': f(13), 'vol': f(14), 'date': body[17] if len(body) > 17 else '',
        }
    return out


def daily_complete(rows, target_date):
    for r in reversed(rows):
        if r.get('d') != target_date:
            continue
        vals = [r.get(k) for k in ('o', 'h', 'l', 'c', 'v', 'p', 's')]
        if all(v not in (None, '', 0) for v in vals):
            return r
    return None


def hq_frozen_ok(q, target_date, earliest='15:00:00'):
    if not q or q.get('date') != target_date:
        return False
    clock = str(q.get('clock') or '')
    if len(clock) == 6:
        clock = clock[:2] + ':' + clock[2:4] + ':' + clock[4:]
    if clock < earliest:
        return False
    return all(q.get(k) not in (None, 0) for k in ('open', 'high', 'low', 'close', 'vol', 'oi', 'settle'))


def night_bars(sym, natural_date):
    """5/15/30/60 分钟线交叉核对，返回 dict[type -> (bars, last_2300_bar)]。"""
    res = {}
    for typ in (5, 15, 30, 60):
        try:
            arr = fetch_jsonp(MIN_API.format(sym=sym, typ=typ))
        except Exception:
            res[typ] = ([], None)
            continue
        cur = [r for r in arr if str(r.get('d') or '').startswith(natural_date)]
        last = cur[-1] if cur else None
        is_2300 = bool(last and str(last.get('d')).endswith('23:00:00')
                       and all(last.get(k) not in (None, '', 0) for k in ('o', 'h', 'l', 'c', 'v')))
        res[typ] = (cur, last if is_2300 else None)
    return res


def has_any_night_trade(res):
    """任一周期存在 21:00+ K 线即认定当晚有夜盘成交。"""
    for _, (cur, _) in res.items():
        for r in cur:
            d = str(r.get('d') or '')
            if len(d) >= 16 and d[11:16] >= '21:00' and float(r.get('v') or 0) > 0:
                return True
    return False


def mark_no_night(date_str):
    p = ROOT / 'market_calendar.json'
    data = json.loads(p.read_text(encoding='utf-8')) if p.is_file() else {'no_night_dates': []}
    dates = set(data.get('no_night_dates') or [])
    dates.add(date_str)
    data['no_night_dates'] = sorted(dates)
    data['updated_at'] = datetime.now(V6.CN_TZ).isoformat(timespec='seconds')
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')


def run_day(target_date, max_wait_minutes, interval):
    deadline = time.time() + max_wait_minutes * 60
    attempt = 0
    while True:
        attempt += 1
        hq = parse_hq()
        daily = {}
        for sym in CONTRACTS:
            try:
                daily[sym] = daily_complete(fetch_jsonp(DAILY_API.format(sym=sym)), target_date)
            except Exception:
                daily[sym] = None
        complete = all(daily[s] is not None for s in CONTRACTS)
        if complete:
            return {
                'status': 'READY', 'mode': 'day', 'session': V6.DAY_SESSION,
                'natural_date': target_date, 'close_ts': f'{target_date}T15:00:00+08:00',
                'fetched_at': datetime.now(V6.CN_TZ).isoformat(timespec='seconds'),
                'attempts': attempt, 'fallback_used': False,
                'data': {s: {'source': 'getDailyKLine', **{k: daily[s][k] for k in ('d', 'o', 'h', 'l', 'c', 'v', 'p', 's')}}
                         for s in CONTRACTS},
                'hq': hq,
            }
        fallback_ok = all(hq_frozen_ok(hq.get(s), target_date) for s in CONTRACTS)
        if fallback_ok and time.time() >= deadline - max_wait_minutes * 60 + 60:
            # 至少等过 1 轮后，允许 hq 15:00 定格快照兜底
            return {
                'status': 'READY', 'mode': 'day', 'session': V6.DAY_SESSION,
                'natural_date': target_date, 'close_ts': f'{target_date}T15:00:00+08:00',
                'fetched_at': datetime.now(V6.CN_TZ).isoformat(timespec='seconds'),
                'attempts': attempt, 'fallback_used': True,
                'note': '新浪日线接口尚未落库，使用 hq.sinajs.cn 15:00后定格快照兜底',
                'data': {s: {'source': 'hq_fallback', 'd': target_date,
                             'o': hq[s]['open'], 'h': hq[s]['high'], 'l': hq[s]['low'],
                             'c': hq[s]['close'], 'v': hq[s]['vol'],
                             'p': hq[s]['oi'], 's': hq[s]['settle']}
                         for s in CONTRACTS},
                'hq': hq,
            }
        if time.time() >= deadline:
            return {
                'status': 'TIMEOUT', 'mode': 'day', 'natural_date': target_date,
                'attempts': attempt, 'missing': [s for s in CONTRACTS if daily[s] is None],
                'hq': hq,
            }
        time.sleep(interval)


def run_night(natural_date, max_wait_minutes, interval):
    now = datetime.now(V6.CN_TZ)
    # 当晚夜盘尚未开市（21:00 前）不允许判定「无夜盘」，避免误标豁免
    if natural_date == now.strftime('%Y-%m-%d') and (now.hour * 60 + now.minute) < 21 * 60:
        return {
            'status': 'TOO_EARLY', 'mode': 'night', 'natural_date': natural_date,
            'message': '北京时间21:00前夜盘尚未开市，不判定NO_NIGHT_SESSION',
            'fetched_at': now.isoformat(timespec='seconds'),
        }
    deadline = time.time() + max_wait_minutes * 60
    attempt = 0
    night_syms = [s for s in CONTRACTS if CONTRACTS[s] in V6.NIGHT_VARIETIES]
    while True:
        attempt += 1
        hq = parse_hq()
        check = {s: night_bars(s, natural_date) for s in night_syms}
        any_trade = any(has_any_night_trade(check[s]) for s in night_syms)
        if not any_trade:
            # 再等一轮确认 21:00 后确实无成交，避免刚开盘误判
            if attempt >= 2 or time.time() >= deadline:
                mark_no_night(natural_date)
                return {
                    'status': 'NO_NIGHT_SESSION', 'mode': 'night',
                    'natural_date': natural_date, 'attempts': attempt,
                    'message': '当晚21:00后无夜盘成交（节假日前夜/交易所无夜盘），已记入 market_calendar.json，保持当日 day_1500 为权威节点',
                    'fetched_at': datetime.now(V6.CN_TZ).isoformat(timespec='seconds'),
                }
            time.sleep(interval)
            continue
        ready = all(any(check[s][t][1] is not None for t in (5, 15, 30, 60)) for s in night_syms)
        if ready:
            return {
                'status': 'READY', 'mode': 'night', 'session': V6.NIGHT_SESSION,
                'natural_date': natural_date, 'close_ts': f'{natural_date}T23:00:00+08:00',
                'trading_date': V6.next_trading_date(natural_date),
                'fetched_at': datetime.now(V6.CN_TZ).isoformat(timespec='seconds'),
                'attempts': attempt,
                'data': {s: {str(t): (check[s][t][1] or {}) for t in (5, 15, 30, 60)}
                         for s in night_syms},
                'hq': hq,
            }
        if time.time() >= deadline:
            return {
                'status': 'TIMEOUT', 'mode': 'night', 'natural_date': natural_date,
                'attempts': attempt,
                'missing': [s for s in night_syms if not any(check[s][t][1] is not None for t in (5, 15, 30, 60))],
                'hq': hq,
            }
        time.sleep(interval)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', choices=('day', 'night'), required=True)
    ap.add_argument('--date', default='', help='自然日 YYYY-MM-DD，默认今天（北京时间）')
    ap.add_argument('--max-wait', type=int, default=0, help='最长等待分钟数，日盘默认12、夜盘默认10')
    ap.add_argument('--interval', type=int, default=60, help='重试间隔秒数，默认60')
    ap.add_argument('--out', default='', help='结果 JSON 落盘路径（可选）')
    args = ap.parse_args()
    natural = args.date or datetime.now(V6.CN_TZ).strftime('%Y-%m-%d')
    if args.mode == 'day':
        result = run_day(natural, args.max_wait or 12, args.interval)
    else:
        result = run_night(natural, args.max_wait or 10, args.interval)
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding='utf-8')
    print(text)
    if result['status'] == 'NO_NIGHT_SESSION':
        print('NO_NIGHT_SESSION')
        return 0
    return 0 if result['status'] == 'READY' else 3


if __name__ == '__main__':
    sys.exit(main())
