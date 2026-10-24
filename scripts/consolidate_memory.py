"""把零碎的历史情节回填成「情节卡」（手动跑，平时由 keeper 夜里自动做）。

机制：白天每轮对话都会写几条 events（谁说了什么、发生了什么，二三十字一条）。
攒一天几百条就成了流水账，聊天时看不到重点。夜里巩固任务把它们重组成
几张 120~200 字的记忆（episodes），碎片只归档、不删除。

用法：
    .venv\\Scripts\\python.exe scripts\\consolidate_memory.py --dry-run
    .venv\\Scripts\\python.exe scripts\\consolidate_memory.py                     # 补所有欠着的
    .venv\\Scripts\\python.exe scripts\\consolidate_memory.py --day 2026-10-20   # 补到指定那天
    .venv\\Scripts\\python.exe scripts\\consolidate_memory.py --day 2026-10-20 --uid 100000001
    .venv\\Scripts\\python.exe scripts\\consolidate_memory.py --day 2026-10-20 --uid 100000001 --force

--force 会把已经归档的碎片一起重做（重做会替换当天已有的情节卡）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from qqbot import personas  # noqa: E402
from qqbot.brain import Brain  # noqa: E402
from qqbot.config import settings  # noqa: E402
from qqbot.emotion import Mood  # noqa: E402
from qqbot.memory import MemoryService  # noqa: E402
from qqbot.store import Store  # noqa: E402


def show(out: object) -> None:
    print(json.dumps(out, ensure_ascii=False, indent=2, default=str))


async def run(args: argparse.Namespace) -> int:
    store = Store(settings.db_path)
    if not settings.memory_episodes_enabled:
        print("MEMORY_EPISODES_ENABLED=0，巩固功能没开")
        return 1
    brain = Brain()
    if not brain.ready:
        print("DEEPSEEK_API_KEY 没配，模型用不了")
        return 1
    memory = MemoryService(store, brain, Mood(store))
    day = args.day or datetime.now().strftime("%Y-%m-%d")

    try:
        if args.uid is not None:
            if args.dry_run:
                rows = store.events_of_day(
                    day, user_id=args.uid, include_archived=args.force
                )
                print(f"{day} uid={args.uid} 待巩固碎片：{len(rows)} 条")
                for item in rows[:5]:
                    print(f"  [{item['id']}] {item.get('summary')}")
                return 0
            token = personas.use(personas.active(args.uid))
            try:
                out = await memory.consolidate(day, args.uid, force=args.force)
            finally:
                personas.reset(token)
            show(out)
            return 0 if out.get("cards") else 1

        if args.dry_run:
            pairs = store.pending_consolidation(day, include_day=True, limit=args.limit)
            if not pairs:
                print(f"到 {day} 为止没有欠着的巩固 ✅")
                return 0
            for row in pairs:
                print(f"{row['day']}  uid={row['user_id']}  persona={row['persona']}  碎片 {row['n']} 条")
            return 0

        results = await memory.consolidate_pending(
            through_day=day, include_day=True, limit=args.limit
        )
        if not results:
            print(f"到 {day} 为止没有欠着的巩固 ✅")
            return 0
        show(results)
        return 0 if all(not item.get("error") for item in results) else 1
    finally:
        await brain.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="把零碎情节回填成情节卡")
    parser.add_argument("--day", help="巩固到哪一天（含当天），默认今天")
    parser.add_argument("--uid", type=int, help="只看某个人（需要同时给 --day）")
    parser.add_argument("--force", action="store_true", help="连已归档的碎片一起重做")
    parser.add_argument("--dry-run", action="store_true", help="只看有多少欠着的，不调用模型")
    parser.add_argument("--limit", type=int, default=8, help="一次最多补几组（日子 × 人）")
    args = parser.parse_args()
    if args.uid is not None and not args.day:
        parser.error("--uid 要和 --day 一起用")
    raise SystemExit(asyncio.run(run(args)))


if __name__ == "__main__":
    main()
