#!/usr/bin/env python3
"""六大品种期货监控终端自动更新脚本（支持工作日与法定节假日过滤）"""
import argparse
import datetime
import json
from pathlib import Path

# 中国法定节假日示例列表（每年底按国务院办公厅放假通知更新）
CN_HOLIDAYS = {
    "2026-01-01", "2026-01-02", "2026-01-03",
    "2026-02-16", "2026-02-17", "2026-02-18", "2026-02-19", "2026-02-20",
    "2026-04-04", "2026-04-05", "2026-04-06",
    "2026-05-01", "2026-05-02", "2026-05-03", "2026-05-04", "2026-05-05",
    "2026-06-19", "2026-06-20", "2026-06-21",
    "2026-09-25", "2026-09-26", "2026-09-27",
    "2026-10-01", "2026-10-02", "2026-10-03", "2026-10-04", "2026-10-05", "2026-10-06", "2026-10-07",
}

MORNING_IDS = ["lh", "jd"]             # 08:45 早班：生猪、鸡蛋
EVENING_IDS = ["jm", "rb", "bu", "p"]   # 20:45 晚班：焦煤、螺纹钢、沥青、棕榈油

def is_trading_day(dt: datetime.date) -> bool:
    if dt.weekday() >= 5:
        return False
    if dt.strftime("%Y-%m-%d") in CN_HOLIDAYS:
        return False
    return True

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", choices=["morning", "evening"], required=True)
    args = parser.parse_args()

    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    if not is_trading_day(now.date()):
        print(f"[{now}] 非交易日（周末或法定节假日），跳过自动更新。")
        return

    targets = MORNING_IDS if args.batch == "morning" else EVENING_IDS
    print(f"[{now}] 开始执行 {args.batch} 批次更新，目标品种: {targets}")
    # 在此处接入 akshare / 交易所接口拉取最新行情与基本面，跑完 6 道硬校验后写入 data/latest.json
    data_file = Path(__file__).resolve().parent.parent / "data" / "latest.json"
    payload = json.loads(data_file.read_text(encoding="utf-8")) if data_file.exists() else {}
    payload["updated_at"] = now.strftime("%Y-%m-%d %H:%M:%S")
    payload["last_batch"] = args.batch
    data_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"已更新 {data_file}")

if __name__ == "__main__":
    main()
