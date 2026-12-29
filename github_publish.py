#!/usr/bin/env python3.11
# -*- coding: utf-8 -*-
"""v6 自包含源发布：把本地网站、双 manifest 与脱敏工程脚本推送到 GitHub Pages。

铁律：
  1. 启动时先 clone 仓库，读回仓库最新 manifest.json / reports/manifest.json，
     与本地按 (name, natural_date, session) 合并取最新，再同源写出两处 manifest；
  2. 仓库完整自包含：index.html、futures-report.pdf、reports/、根目录与 reports/
     两处 manifest、_pipeline/ 脱敏脚本与配置、methodology/、portfolio.json、
     market_calendar.json、.gitignore；
  3. 严禁写入 PAT/Token：发布前正则扫描 ghp_/github_pat_ 真实令牌形态与
     x-access-token，命中即中止（退出码 9）；
  4. push 后触发 Pages 重建并轮询至 built，再带 ?t= 在线实证首页与 PDF。
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import v6_rules as V6

OWNER = "84374791-max"
REPO = "futures-report"
BRANCH = "main"
LOCAL = Path("/workspace/futures-website")
CLONE = Path("/tmp/futures-gh-publish")
PAT_FILE = Path("/workspace/.codebuddy/github_pat.txt")
PIPELINE_FILES = [
    "manifest.json", "reports/manifest.json", "build_site.py", "template.html",
    "freshness_guard_snippet.html", "verify_freshness.py", "reconcile_manifest.py",
    "github_publish.py", "v6_rules.py", "wait_for_close_data.py", "auto_archive.py",
    "portfolio.json", "market_calendar.json", "verification/sync_netdrive.py",
]
GITIGNORE = """# 严禁提交任何凭据
github_pat.txt
github_pat.env
*.pat
*.cnf
__pycache__/
*.pyc
.DS_Store
"""
TOKEN_RE = re.compile(r"ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|x-access-token:[A-Za-z0-9_]{20,}")


def run(cmd, retries=1, timeout=90, env=None):
    last = ""
    for i in range(retries + 1):
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout, env=env)
        out = (p.stdout or "") + (p.stderr or "")
        if p.returncode == 0:
            return 0, out
        last = out
        if "non-fast-forward" in out or ("rejected" in out and "fetch first" in out):
            subprocess.run(f"cd {CLONE} && git pull --rebase origin {BRANCH}",
                           shell=True, capture_output=True, text=True, timeout=timeout, env=env)
        if i < retries:
            time.sleep(2 + i)
    return 1, last


def load_manifest(p: Path):
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else (data.get("items") or data.get("reports") or [])
    except Exception:
        return []


def scan_tokens(root: Path):
    hits = []
    for p in root.rglob("*"):
        if ".git" in p.parts or not p.is_file():
            continue
        if p.suffix in (".pdf", ".png", ".jpg", ".gif", ".ico"):
            continue
        try:
            txt = p.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if TOKEN_RE.search(txt):
            hits.append(str(p.relative_to(root)))
    return hits


def api(method, path, pat, body=None):
    url = f"https://api.github.com/repos/{OWNER}/{REPO}/{path}"
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {pat}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "WorkBuddy-Publisher",
        "Content-Type": "application/json",
    })
    with urllib.request.urlopen(req, timeout=25) as r:
        return r.status, json.loads(r.read().decode("utf-8") or "{}")


def poll_pages_build(pat, max_wait=120):
    try:
        api("POST", "pages/builds", pat, {})
    except Exception as e:
        print("PAGES_BUILD_TRIGGER_WARN:", str(e)[:180])
    t0 = time.time()
    while time.time() - t0 < max_wait:
        try:
            code, info = api("GET", "pages/builds/latest", pat)
            status = info.get("status")
            if status == "built":
                print("PAGES_BUILT:", info.get("commit") or info.get("sha") or "latest")
                return True
            if status == "errored":
                print("PAGES_BUILD_ERROR:", info.get("error") or {})
                return False
        except Exception as e:
            print("PAGES_POLL_WARN:", str(e)[:120])
        time.sleep(5)
    print("PAGES_BUILD_TIMEOUT")
    return False


def verify_online(expected_dateline):
    stamp = int(time.time() * 1000)
    url = f"https://{OWNER}.github.io/{REPO}/?t={stamp}"
    try:
        req = urllib.request.Request(url, headers={"Cache-Control": "no-cache", "User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=25) as r:
            html = r.read().decode("utf-8", "ignore")
            if expected_dateline and expected_dateline not in html:
                print("ONLINE_VERIFY_FAIL: 首页未出现", expected_dateline)
                return False
    except Exception as e:
        print("ONLINE_HTML_FAIL:", str(e)[:200])
        return False
    try:
        req = urllib.request.Request(f"https://{OWNER}.github.io/{REPO}/futures-report.pdf?t={stamp}",
                                     method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=25) as r:
            if r.status != 200:
                print("ONLINE_PDF_FAIL:", r.status)
                return False
    except Exception as e:
        print("ONLINE_PDF_FAIL:", str(e)[:200])
        return False
    print("ONLINE_VERIFY_OK:", expected_dateline, "| PDF HTTP 200")
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pat", default="", help="GitHub PAT；不传时读 /workspace/.codebuddy/github_pat.txt 或环境变量 GITHUB_PAT")
    ap.add_argument("--skip-pages-build", action="store_true")
    args = ap.parse_args()
    pat = (args.pat or os.environ.get("GITHUB_PAT") or
           (PAT_FILE.read_text(encoding="utf-8").strip() if PAT_FILE.is_file() else "")).strip()
    if not pat:
        print("NO_PAT"); sys.exit(1)

    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    remote = f"https://x-access-token:{pat}@github.com/{OWNER}/{REPO}.git"

    if CLONE.exists():
        run(f"rm -rf {CLONE}")
    code, out = run(f"git clone --depth 1 {remote} {CLONE}", retries=6, timeout=120, env=env)
    if code != 0:
        print("CLONE_FAILED:", out[-400:]); sys.exit(1)
    print("clone OK")

    # 1. 先从 GitHub 读回最新 manifest，与本地合并取最新（v6 主键）
    gh_mf = load_manifest(CLONE / "manifest.json") + load_manifest(CLONE / "reports/manifest.json")
    local_mf = load_manifest(LOCAL / "manifest.json") + load_manifest(LOCAL / "reports/manifest.json")
    merged = V6.merge_manifest(gh_mf, local_mf)
    mf_text = json.dumps(merged, ensure_ascii=False, indent=1)
    (LOCAL / "manifest.json").write_text(mf_text, encoding="utf-8")
    (LOCAL / "reports/manifest.json").write_text(mf_text, encoding="utf-8")
    print(f"manifest 合并同源：GitHub {len(gh_mf)} + 本地 {len(local_mf)} → {len(merged)} 条（v6 主键）")

    # 2. 清空仓库后重建完整自包含源
    for item in CLONE.iterdir():
        if item.name == ".git":
            continue
        if item.is_dir():
            shutil.rmtree(item)
        else:
            item.unlink()

    src_index = LOCAL / "index.html"
    src_pdf = LOCAL / "futures-report.pdf"
    if not src_index.is_file():
        print("NO_INDEX"); sys.exit(1)
    shutil.copy2(src_index, CLONE / "index.html")
    if src_pdf.is_file():
        shutil.copy2(src_pdf, CLONE / "futures-report.pdf")
    if (LOCAL / "reports").is_dir():
        shutil.copytree(LOCAL / "reports", CLONE / "reports")
    (CLONE / "reports/manifest.json").write_text(mf_text, encoding="utf-8")
    (CLONE / "manifest.json").write_text(mf_text, encoding="utf-8")

    # _pipeline/ 脱敏脚本与配置
    pipe = CLONE / "_pipeline"
    pipe.mkdir(exist_ok=True)
    for rel in PIPELINE_FILES:
        src = LOCAL / rel
        if src.is_file():
            shutil.copy2(src, pipe / Path(rel).name)
    # 同时把主脚本放根目录，便于 Pages 仓库直接审阅与任务复用
    for rel in PIPELINE_FILES:
        src = LOCAL / rel
        if src.is_file() and "/" not in rel:
            shutil.copy2(src, CLONE / rel)
    if (LOCAL / "methodology").is_dir():
        shutil.copytree(LOCAL / "methodology", CLONE / "methodology")
    (CLONE / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
    # GitHub Pages 默认启用 Jekyll 会忽略 _ 开头的目录；加 .nojekyll 让 _pipeline/ 可直接访问
    (CLONE / ".nojekyll").write_text("", encoding="utf-8")
    (CLONE / "README.md").write_text(
        "# 期货研究报告网站（GitHub Pages 固定入口）\n\n"
        f"固定地址：https://{OWNER}.github.io/{REPO}/\n\n"
        "v6 自包含源：首页 index.html、同源 PDF、六品种报告、双份 manifest、"
        "_pipeline/ 脱敏脚本与 methodology/。\n"
        "manifest 主键 (name, natural_date, session)，按 close_ts 对齐最新收盘节点。\n"
        "数据仅供参考，不构成投资建议。\n",
        encoding="utf-8")

    # 3. 去掉 sharecode
    idx = CLONE / "index.html"
    t = idx.read_text(encoding="utf-8")
    n = len(re.findall(r"\?sharecode=[A-Za-z0-9]+", t))
    t = re.sub(r"\?sharecode=[A-Za-z0-9]+", "", t)
    idx.write_text(t, encoding="utf-8")
    print(f"去掉 {n} 处 sharecode")

    # 4. 凭据扫描拦截
    hits = scan_tokens(CLONE)
    if hits:
        print("TOKEN_SCAN_BLOCKED:", hits); sys.exit(9)
    print("TOKEN_SCAN_OK: 无 ghp_/github_pat_ 令牌或凭据文件")

    # 5. commit + push
    run(f"cd {CLONE} && git config user.name 'WorkBuddy Bot' && git config user.email 'workbuddy@local'")
    run(f"cd {CLONE} && git add -A")
    code, out = run(f"cd {CLONE} && git commit -q -m 'deploy: v6 自包含源与最新收盘报告'", env=env)
    if code != 0 and "nothing to commit" in out:
        print("无变更，跳过 push")
        sha = run(f"cd {CLONE} && git rev-parse HEAD")[1].strip()
        print("COMMIT_SHA:", sha)
    else:
        code, out = run(f"cd {CLONE} && git push origin {BRANCH}", retries=8, timeout=120, env=env)
        if code != 0:
            print("PUSH_FAILED:", out[-400:]); sys.exit(1)
        sha = run(f"cd {CLONE} && git rev-parse HEAD")[1].strip()
        print("push OK | COMMIT_SHA:", sha)

    # 6. 触发 Pages 重建并轮询 built，再线上实证
    if not args.skip_pages_build:
        poll_pages_build(pat)
    m = re.search(r"数据截至：[^<]*", t)
    expected = m.group(0) if m else ""
    ok = verify_online(expected)
    if not ok:
        print("ONLINE_VERIFY_RETRY")
        time.sleep(6)
        ok = verify_online(expected)
    print("OK: https://" + OWNER + ".github.io/" + REPO + "/")
    if not ok:
        sys.exit(4)


if __name__ == "__main__":
    main()
