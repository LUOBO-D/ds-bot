"""多角色卡：assets/personas/<slug>.md，当前生效的写在 active.json。

- 角色卡是纯 Markdown 正文，直接作为 system prompt 的 persona 段。
- 切换只改指针文件，下一轮请求立即生效（不需要重启）。
- 记忆 / 情绪 / 生活线都按角色 slug 隔离；每个好友可以选自己的角色（users 映射）。
- 运行期用 contextvar 标记「当前是谁在聊」，避免并发时串角色。
"""

from __future__ import annotations

import contextvars
import json
import re
import time
from pathlib import Path
from typing import Any

from .config import settings

FALLBACK_PERSONA = "xiaojingyu"

# 卡里没写「名字：」时的兜底显示名
KNOWN_NAMES = {
    "xiaojingyu": "大肥鱼",
    "xiaojingyu-chat": "小鲸鱼（私聊版）",
}

GENERIC_HEADINGS = {
    "你是谁",
    "人设",
    "设定",
    "角色",
    "角色卡",
    "说话方式",
    "说话铁律",
    "性格",
    "底线",
    "气质",
    "背景",
    "外貌",
    "关系",
}

_CTX: contextvars.ContextVar[str | None] = contextvars.ContextVar("persona_slug", default=None)


def _dir() -> Path:
    path = settings.personas_dir
    path.mkdir(parents=True, exist_ok=True)
    return path


def _pointer() -> Path:
    return _dir() / "active.json"


def _read_pointer() -> dict[str, Any]:
    try:
        data = json.loads(_pointer().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def slugs() -> list[str]:
    return sorted(path.stem for path in _dir().glob("*.md"))


def path_of(slug: str) -> Path:
    return _dir() / f"{slug}.md"


def exists(slug: str | None) -> bool:
    return bool(slug) and path_of(str(slug)).exists()


def _default_slug() -> str:
    configured = (settings.persona_default or "").strip()
    if exists(configured):
        return configured
    if exists(FALLBACK_PERSONA):
        return FALLBACK_PERSONA
    candidates = slugs()
    return candidates[0] if candidates else ""


def active(uid: int | str | None = None) -> str:
    """某个人的角色卡；uid 为空时取全局默认。"""
    data = _read_pointer()
    if uid is not None:
        users = data.get("users") or {}
        if isinstance(users, dict):
            slug = str(users.get(str(uid)) or "").strip()
            if exists(slug):
                return slug
    slug = str(data.get("active") or "").strip()
    if exists(slug):
        return slug
    return _default_slug()


def current() -> str:
    """当前上下文里生效的角色卡（contextvar 优先），供记忆/情绪等模块使用。"""
    return _CTX.get() or active()


def use(slug: str | None) -> contextvars.Token:
    """把当前上下文切到某个角色卡，返回可用于 reset 的 token。"""
    return _CTX.set(slug if exists(slug) else None)


def reset(token: contextvars.Token) -> None:
    try:
        _CTX.reset(token)
    except Exception:
        pass


def set_active(slug: str, *, uid: int | str | None = None) -> str:
    slug = (slug or "").strip()
    if not exists(slug):
        raise KeyError(slug)
    data = _read_pointer()
    data["at"] = int(time.time())
    if uid is None:
        data["active"] = slug
    else:
        users = data.get("users")
        if not isinstance(users, dict):
            users = {}
        users[str(uid)] = slug
        data["users"] = users
    _pointer().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return slug


def text(slug: str | None = None) -> str:
    slug = slug or current()
    if exists(slug):
        try:
            return path_of(str(slug)).read_text(encoding="utf-8")
        except Exception:
            return ""
    return ""


def _clean_name(value: str) -> str:
    value = value.strip().strip("*`「」\"'“”、 ")
    value = re.split(r"\s*[—\-]{2,}\s*", value)[0]
    return value.strip()


def name(slug: str | None = None) -> str:
    slug = slug or current()
    body = text(slug)
    for pattern in (
        r"名字[:：]\s*([^\n]+)",
        r"^#+\s*角色卡[：:]\s*([^\n]+)",
        r"^#+\s*([^\n]+)",
    ):
        match = re.search(pattern, body, re.M)
        if not match:
            continue
        value = _clean_name(match.group(1))
        if pattern.startswith(r"^#+\s*([^\n]") and value in GENERIC_HEADINGS:
            continue
        if value:
            return value
    return KNOWN_NAMES.get(str(slug or ""), str(slug or ""))


def _norm(value: str) -> str:
    """比对用：去空白、去标点括号、统一小写。"""
    value = (value or "").lower()
    value = re.sub(r"[\s\u3000（）()\[\]【】「」\"'“”、，,。.!！?？·~\-—]+", "", value)
    return value


def resolve(query: str | None) -> str | None:
    """把用户说的名字 / 简称 / slug 对上某张卡（先精确，再最长匹配）。"""
    raw = (query or "").strip().strip("「」\"'“”、").lower()
    if not raw:
        return None
    if exists(raw):
        return raw
    plain = _norm(raw)
    if not plain:
        return None
    # 1) slug / 显示名 / 去掉括号后的名字，完全一致
    for slug in slugs():
        if plain in (_norm(slug), _norm(name(slug))):
            return slug
    # 2) 互相包含，取名字最长的（避免「小鲸鱼」吃掉「小鲸鱼（私聊版）」）
    best: tuple[int, str] | None = None
    for slug in slugs():
        card = _norm(name(slug))
        if not card:
            continue
        if plain in card or card in plain:
            if best is None or len(card) > best[0]:
                best = (len(card), slug)
    if best:
        return best[1]
    # 3) 卡正文里出现过
    for slug in slugs():
        if raw in text(slug).lower():
            return slug
    return None


def rules(slug: str | None = None) -> dict[str, bool]:
    """角色卡对底层规则的覆盖（<slug>.rules.json）；没写的默认全开。

    支持的键：multi（分条规则）/ continuity（连续性）/ variety（防复读），
    用来让个别卡保留自己的说话方式，同时不污染其它卡。
    """
    slug = slug or current()
    flags = {"multi": True, "continuity": True, "variety": True}
    path = _dir() / f"{slug}.rules.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return flags
    if isinstance(data, dict):
        for key in list(flags):
            value = data.get(key)
            if isinstance(value, bool):
                flags[key] = value
    return flags


def listing(uid: int | str | None = None) -> list[dict[str, Any]]:
    current_slug = active(uid)
    out: list[dict[str, Any]] = []
    for slug in slugs():
        body = text(slug)
        lines = [line.strip() for line in body.splitlines() if line.strip() and not line.startswith("#")]
        out.append(
            {
                "slug": slug,
                "name": name(slug),
                "active": slug == current_slug,
                "summary": (lines[0] if lines else "")[:100],
                "rules": rules(slug),
            }
        )
    return out
