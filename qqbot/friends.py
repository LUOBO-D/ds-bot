"""好友标签：谁是谁、关系是什么（只作用于她怎么称呼/对待对方，不泄露私事）。"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from .config import settings

log = logging.getLogger(__name__)

DEFAULT_TAG = "好朋友"
DEFAULT_NOTE = "你们是很好的朋友，可以自在聊天；别人的私事不往外说。"

_cache: dict[str, Any] = {"mtime": None, "data": None}


def data_file() -> Path:
    path = getattr(settings, "friends_file", None)
    if path is None:
        return settings.root / "assets" / "friends.json"
    return Path(path)


def load() -> dict[str, Any]:
    """读好友标签文件，按 mtime 缓存；文件坏了就用空表，不抛错。"""
    path = data_file()
    try:
        mtime = path.stat().st_mtime if path.exists() else None
    except OSError:
        mtime = None
    if _cache["data"] is not None and _cache["mtime"] == mtime:
        return _cache["data"]
    data: dict[str, Any] = {"default": {"tag": DEFAULT_TAG, "note": DEFAULT_NOTE}, "friends": {}}
    if mtime is not None:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                friends = raw.get("friends")
                if isinstance(friends, dict):
                    data["friends"] = {
                        str(uid).strip(): {
                            "tag": str(item.get("tag") or DEFAULT_TAG).strip(),
                            "note": str(item.get("note") or DEFAULT_NOTE).strip(),
                        }
                        for uid, item in friends.items()
                        if isinstance(item, dict)
                    }
                default = raw.get("default")
                if isinstance(default, dict):
                    data["default"] = {
                        "tag": str(default.get("tag") or DEFAULT_TAG).strip(),
                        "note": str(default.get("note") or DEFAULT_NOTE).strip(),
                    }
        except Exception:  # noqa: BLE001
            log.exception("读取好友标签失败：%s", path)
    _cache["mtime"] = mtime
    _cache["data"] = data
    return data


def label(uid: int | str, *, name: str = "") -> str:
    """返回「标签」文案，例如「真正的主人 / 创造者」。"""
    data = load()
    item = data.get("friends", {}).get(str(uid).strip())
    if item is None:
        return data.get("default", {}).get("tag") or DEFAULT_TAG
    return item.get("tag") or DEFAULT_TAG


def note(uid: int | str) -> str:
    """返回「怎么对待他」的一句话说明。"""
    data = load()
    item = data.get("friends", {}).get(str(uid).strip())
    if item is None:
        return data.get("default", {}).get("note") or DEFAULT_NOTE
    return item.get("note") or DEFAULT_NOTE


def block() -> str:
    """给所有好友打的标签（用于注入「你的好友」段）。"""
    data = load()
    lines: list[str] = []
    for uid, item in data.get("friends", {}).items():
        tag = item.get("tag") or DEFAULT_TAG
        note = item.get("note") or ""
        if note:
            lines.append(f"- QQ {uid}：{tag}｜{note}")
        else:
            lines.append(f"- QQ {uid}：{tag}")
    return "\n".join(lines)
