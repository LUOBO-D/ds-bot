"""后台任务健康：每个后台步骤的成败、退避与最近一次结果。

以前后台失败只留一行日志：谁也说不清「昨晚日结跑没跑」「备忘卡了几次」。
这里把每个任务的状态收成一份可查询的数据：

- fails / last_error / next_retry_at：失败计数、原因、下次重试时间
- last_ok_at / last_result：最近一次成功的时间和摘要
- snapshot()：给 /api/state 的 mind.tasks 直接序列化

退避由调用方给（不同任务节奏不同），这里只负责记住和暴露。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from typing import Any

log = logging.getLogger("qqbot.health")

_KV_KEY = "task_health"

# 即使还没跑过，也把这些任务列出来，界面上能看出「未跑过 / 正常 / 失败中」
_TASKS = ("nightly", "consolidate", "memo", "self_review")


class TaskHealth:
    def __init__(self, store: Any) -> None:
        self.store = store
        self._tasks: dict[str, dict[str, Any]] = {}
        try:
            raw = self.store.get_kv(_KV_KEY)
            loaded = json.loads(raw) if raw else {}
            if isinstance(loaded, dict):
                self._tasks = {str(k): dict(v) for k, v in loaded.items() if isinstance(v, dict)}
        except Exception:  # noqa: BLE001
            log.warning("读取后台任务健康状态失败，从空开始")
            self._tasks = {}

    def _persist(self) -> None:
        try:
            self.store.set_kv(_KV_KEY, json.dumps(self._tasks, ensure_ascii=False))
        except Exception:  # noqa: BLE001
            log.warning("保存后台任务健康状态失败")

    def _row(self, name: str) -> dict[str, Any]:
        row = self._tasks.setdefault(name, {})
        return row

    def due(self, name: str) -> bool:
        """这个任务现在可以跑吗（在退避期内就返回 False）。"""
        row = self._tasks.get(name) or {}
        return time.time() >= float(row.get("next_retry_at") or 0)

    def wait_seconds(self, name: str) -> float:
        row = self._tasks.get(name) or {}
        return max(0.0, float(row.get("next_retry_at") or 0) - time.time())

    def ok(self, name: str, result: Any = None) -> None:
        row = self._row(name)
        row.update(
            {
                "fails": 0,
                "last_ok_at": time.time(),
                "last_error": None,
                "last_error_at": None,
                "next_retry_at": 0,
            }
        )
        if result is not None:
            row["last_result"] = _brief(result)
        self._persist()

    def fail(self, name: str, error: Any, *, retry_in: float = 300.0) -> None:
        row = self._row(name)
        fails = int(row.get("fails") or 0) + 1
        row.update(
            {
                "fails": fails,
                "last_error": str(error)[:300],
                "last_error_at": time.time(),
                "next_retry_at": time.time() + max(0.0, retry_in),
            }
        )
        self._persist()
        log.warning(
            "后台任务 %s 失败（第 %d 次），%ds 后重试：%s",
            name,
            fails,
            int(retry_in),
            str(error)[:200],
        )

    def skip(self, name: str, reason: str) -> None:
        row = self._row(name)
        row["last_skipped"] = str(reason)[:120]
        row["last_skipped_at"] = time.time()
        self._persist()

    def snapshot(self) -> dict[str, Any]:
        now = time.time()
        out: dict[str, Any] = {}
        for name in sorted(set(self._tasks) | set(_TASKS)):
            row = self._tasks.get(name) or {}
            item = dict(row)
            item["retry_in"] = int(max(0.0, float(item.get("next_retry_at") or 0) - now))
            last_ok = float(item.get("last_ok_at") or 0)
            last_err = float(item.get("last_error_at") or 0)
            if not last_ok and not last_err:
                item["status"] = "never"
            elif item.get("last_error") and last_err >= last_ok:
                item["status"] = "failing"
            else:
                item["status"] = "ok"
            for key in ("last_ok_at", "last_error_at", "last_skipped_at"):
                ts = item.get(key)
                item[key] = _iso(ts) if ts else None
            item.pop("next_retry_at", None)
            out[name] = item
        return out


def _brief(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _brief(v) for k, v in list(value.items())[:8]}
    if isinstance(value, list):
        return [_brief(v) for v in value[:5]]
    if isinstance(value, str):
        return value[:200]
    return value


def _iso(ts: Any) -> str:
    try:
        return datetime.fromtimestamp(float(ts)).strftime("%m-%d %H:%M:%S")
    except Exception:  # noqa: BLE001
        return ""
