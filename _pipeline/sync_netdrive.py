#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""v6 网盘串行同步：严格票据成套绑定 + PUT HTTP 200 + file_upload_complete 落库。

每个文件串行执行：file_upload → 0600 临时 cnf 原样校验 → curl PUT → HTTP 200 →
file_upload_complete。绝不混用不同申请的 curl_config/curl_url/confirm_key/task_id。
上传慢/失败只影响网盘归档，不影响已上线的 GitHub Pages。
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import requests

MCP = 'http://netdrive.agent-gateway.auth-proxy.local/mcp'
ROOT = Path('/workspace/futures-website')
D_ROOT = 'ahBXzgqXHKDP'
D_WEB = 'aZnVzwHzsQzB'
D_REP = 'aTVqNzwKWcRk'
D_VAR = {
    '生猪': 'axqcfyQkqLOU',
    '鸡蛋': 'aoNWFsXghCSK',
    '棕榈油': 'aguoHcxltkjD',
    '焦煤': 'ankRhXUPpkPP',
    '沥青': 'amZkFbKOyqkU',
    '螺纹钢': 'asjuCGKwpaHC',
}
HDR = {'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}


def call(name, args):
    payload = {'jsonrpc': '2.0', 'id': int(time.time() * 1000) % 1000000,
               'method': 'tools/call', 'params': {'name': name, 'arguments': args}}
    for attempt in range(3):
        try:
            r = requests.post(MCP, headers=HDR, json=payload, timeout=60)
            if r.status_code != 200:
                raise RuntimeError(f'HTTP {r.status_code}')
            obj = r.json()
            if 'error' in obj:
                raise RuntimeError(str(obj['error'])[:300])
            content = obj['result']['content']
            text = content[0]['text'] if content else '{}'
            return json.loads(text)
        except Exception as e:
            if attempt == 2:
                raise
            time.sleep(2 + attempt)


def put_file(cfg, url, local):
    cnf = '/tmp/upload_active.cnf'
    with open(cnf, 'w', encoding='utf-8') as f:
        f.write(cfg)
    os.chmod(cnf, 0o600)
    try:
        with open(cnf, 'r', encoding='utf-8') as f:
            readback = f.read()
        if readback != cfg or not cfg:
            raise RuntimeError('cnf 读回校验不一致')
        cmd = ['curl', '-sS', '-w', '\nHTTP_CODE:%{http_code}\n',
               '-X', 'PUT', '-K', cnf, '-T', str(local), url]
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        code = ''
        for line in p.stdout.splitlines():
            if line.startswith('HTTP_CODE:'):
                code = line.split(':', 1)[1].strip()
        return p.returncode == 0 and code == '200', code, p.stderr.strip()[:200]
    finally:
        try:
            os.remove(cnf)
        except OSError:
            pass


def upload_one(dir_id, file_name, local):
    local = Path(local)
    size = local.stat().st_size
    resp = call('tdrive.file_upload', {
        'dir_id': dir_id, 'file_name': file_name, 'file_size': size,
        'conflict_strategy': 'overwrite',
    })
    d = resp.get('data', resp) if isinstance(resp, dict) else resp
    cfg, url = d.get('curl_config'), d.get('curl_url')
    ckey, tid = d.get('confirm_key'), d.get('task_id')
    if not (cfg and url and ckey and tid):
        raise RuntimeError(f'票据不完整: {file_name} keys={sorted(d.keys())}')
    ok, code, err = put_file(cfg, url, local)
    if not ok:
        # 最多重新申请一次票据，总 PUT 尝试不超过 3 次
        resp = call('tdrive.file_upload', {
            'dir_id': dir_id, 'file_name': file_name, 'file_size': size,
            'conflict_strategy': 'overwrite',
        })
        d = resp.get('data', resp) if isinstance(resp, dict) else resp
        cfg, url = d.get('curl_config'), d.get('curl_url')
        ckey, tid = d.get('confirm_key'), d.get('task_id')
        ok, code, err = put_file(cfg, url, local)
        if not ok:
            raise RuntimeError(f'PUT 失败 {file_name} HTTP={code} err={err}')
    done = call('tdrive.file_upload_complete', {
        'dir_id': dir_id, 'file_name': file_name, 'file_size': size,
        'confirm_key': ckey, 'task_id': tid,
    })
    return done


def build_list():
    items = []
    root_files = ['index.html', 'futures-report.pdf', 'manifest.json', 'template.html',
                  'freshness_guard_snippet.html', 'build_site.py', 'verify_freshness.py',
                  'v6_rules.py', 'wait_for_close_data.py', 'github_publish.py',
                  'market_calendar.json']
    web_files = ['index.html', 'futures-report.pdf', 'build_site.py', 'template.html',
                 'freshness_guard_snippet.html', 'verify_freshness.py', 'v6_rules.py',
                 'wait_for_close_data.py', 'github_publish.py', 'market_calendar.json']
    for f in root_files:
        items.append((D_ROOT, f, ROOT / f))
    for f in web_files:
        items.append((D_WEB, f, ROOT / f))
    items.append((D_REP, 'manifest.json', ROOT / 'reports/manifest.json'))
    mf = json.loads((ROOT / 'manifest.json').read_text(encoding='utf-8'))
    for e in mf:
        if e.get('close_ts') != '2026-12-29T15:00:00+08:00':
            continue
        name = e.get('name')
        did = D_VAR.get(name)
        if not did:
            continue
        for key in ('html_path', 'md_path'):
            rel = e.get(key)
            if rel:
                items.append((did, Path(rel).name, ROOT / rel))
    return items


def main():
    items = build_list()
    ok, fail = 0, []
    for idx, (did, fn, path) in enumerate(items, 1):
        if not path.is_file():
            fail.append((fn, 'LOCAL_MISSING'))
            print(f'[{idx}/{len(items)}] SKIP {fn}: 本地文件不存在')
            continue
        try:
            upload_one(did, fn, path)
            ok += 1
            print(f'[{idx}/{len(items)}] OK {fn} ({path.stat().st_size} B)')
        except Exception as e:
            fail.append((fn, str(e)[:200]))
            print(f'[{idx}/{len(items)}] FAIL {fn}: {str(e)[:200]}')
    print(f'\n网盘同步完成：{ok}/{len(items)} 成功；失败 {len(fail)}')
    if fail:
        print('FAILURES:', fail)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())
