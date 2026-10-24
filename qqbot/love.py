"""大肥鱼自己的本子：一个只允许她写 Markdown 文档的文件夹（love/）。

安全边界：
- 只能落在 love/ 目录里，不建子目录，不允许路径穿越；
- 只允许 .md，文件名由日期 + 标题生成，不可指定任意路径；
- 单篇正文有上限，每天写的篇数有上限；
- 只写不读别的文件、不执行任何命令。

写入入口（两条）：
1. 聊天时她在回复末尾用 [[love]]…[[/love]] 块表达「想写下来」，由 AutoReply 落盘；
2. 夜间日记生成后，把当天那篇日记抄一份进本子（预留，见 MemoryService）。
"""
from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from . import personas
from .config import ROOT, settings

log = logging.getLogger("qqbot.love")

_SLUG_RE = re.compile(r"[^0-9A-Za-z\u4e00-\u9fa5_-]+")
_TITLE_MAX = 40
_FRONT_MAX = 120


class LoveNotes:
    """只读列表 + 只写 Markdown 的小本子。"""

    def __init__(self, store: Any, root: Path | None = None) -> None:
        self.store = store
        configured = Path(root or (ROOT / str(settings.love_dir or "love")))
        self.root = configured.resolve()
        self.stats: dict[str, Any] = {
            "written": 0,
            "skipped": 0,
            "denied": 0,
            "errors": 0,
            "last_file": None,
            "last_error": None,
        }
        try:
            self.root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:  # noqa: BLE001
            self.stats["last_error"] = f"无法创建目录：{exc}"
            log.warning("love 目录创建失败：%s", exc)

    # ------------------------------------------------------------------ 边界
    def _inside_root(self, path: Path) -> bool:
        try:
            path.resolve().relative_to(self.root)
            return True
        except (ValueError, OSError):
            return False

    def _root_ok(self) -> bool:
        """本子必须落在工程根目录之内，防止配置指向系统目录。"""
        try:
            self.root.relative_to(ROOT.resolve())
            return True
        except (ValueError, OSError):
            return False

    @staticmethod
    def _clean(text: str, limit: int) -> str:
        text = " ".join(str(text or "").replace("\r\n", "\n").splitlines()) if limit <= _TITLE_MAX else str(text or "")
        return text.strip()[:limit]

    @staticmethod
    def _slug(title: str) -> str:
        slug = _SLUG_RE.sub("-", title).strip("-_")
        return (slug or "note")[:48]

    def _persona(self) -> str:
        try:
            return personas.current() or "default"
        except Exception:  # noqa: BLE001
            return "default"

    def _day(self, day: str | None = None) -> str:
        return day or datetime.now().strftime("%Y-%m-%d")

    # ------------------------------------------------------------------ 写入
    def write(
        self,
        title: str,
        body: str,
        *,
        source: str = "chat",
        persona: str | None = None,
        day: str | None = None,
    ) -> dict[str, Any]:
        if not settings.love_enabled:
            return {"ok": False, "skipped": "disabled"}
        if not self._root_ok():
            self.stats["denied"] += 1
            return {"ok": False, "denied": "本子目录不在工程内，已拒绝"}
        title = " ".join(str(title or "").replace("\n", " ").split())[: _TITLE_MAX].strip()
        body = str(body or "").replace("\r\n", "\n").strip()
        if len(body) < 4:
            self.stats["skipped"] += 1
            return {"ok": False, "skipped": "empty"}
        body = body[: int(settings.love_max_chars)]
        day = self._day(day)
        persona = persona or self._persona()

        key = f"love_writes:{day}:{persona}"
        used = int(self.store.get_kv(key, 0) or 0)
        if used >= int(settings.love_daily_max):
            self.stats["skipped"] += 1
            return {"ok": False, "skipped": "daily cap"}

        base = f"{day}-{self._slug(title or 'note')}"
        path = self.root / f"{base}.md"
        index = 2
        while path.exists():
            path = self.root / f"{base}-{index}.md"
            index += 1
            if index > 99:
                self.stats["errors"] += 1
                return {"ok": False, "error": "文件名冲突过多"}
        if not self._inside_root(path):
            self.stats["denied"] += 1
            return {"ok": False, "denied": "路径越界"}

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        content = (
            f"# {title or '（无题）'}\n\n"
            f"- 写于：{stamp}\n"
            f"- 来自：{source}\n\n"
            f"{body}\n"
        )
        tmp = self.root / f".{base}.tmp"
        try:
            tmp.write_text(content, encoding="utf-8", newline="\n")
            os.replace(tmp, path)
        except OSError as exc:  # noqa: BLE001
            self.stats["errors"] += 1
            self.stats["last_error"] = str(exc)
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            log.warning("写入本子失败：%s", exc)
            return {"ok": False, "error": str(exc)}

        self.store.set_kv(key, used + 1)
        self.stats["written"] += 1
        self.stats["last_file"] = path.name
        try:
            self.store.audit(
                "love",
                "write",
                {"file": path.name, "source": source, "chars": len(body)},
                {"ok": True},
                True,
            )
        except Exception:  # noqa: BLE001
            log.exception("本子审计写入失败")
        log.info("她把一段话写进了本子：%s（%d 字）", path.name, len(body))
        return {"ok": True, "file": path.name, "chars": len(body), "day": day}

    # ------------------------------------------------------------------ 读取
    def files(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.root.is_dir():
            return []
        rows: list[dict[str, Any]] = []
        for path in self.root.glob("*.md"):
            if path.name.startswith(".") or path.name.lower() == "readme.md":
                continue
            try:
                stat = path.stat()
            except OSError:
                continue
            rows.append(
                {
                    "name": path.name,
                    "size": stat.st_size,
                    "mtime": stat.st_mtime,
                    "title": self._title_of(path),
                }
            )
        rows.sort(key=lambda item: item["mtime"], reverse=True)
        return rows[: max(1, limit)]

    @staticmethod
    def _title_of(path: Path) -> str:
        try:
            with path.open(encoding="utf-8") as handle:
                first = handle.readline().strip()
        except OSError:
            return path.stem
        if first.startswith("#"):
            return first.lstrip("#").strip()[:80]
        return path.stem

    def read(self, name: str, *, max_chars: int = 12000) -> str:
        clean = str(name or "").strip()
        if not clean.endswith(".md") or "/" in clean or "\\" in clean or clean.startswith("."):
            return ""
        path = (self.root / clean).resolve()
        if not self._inside_root(path) or not path.is_file():
            return ""
        try:
            return path.read_text(encoding="utf-8")[:max_chars]
        except OSError:
            return ""

    # ------------------------------------------------------------------ 提示词
    def block(self, *, limit: int = 2) -> str:
        if not settings.love_enabled or not self._root_ok():
            return ""
        rows = self.files(limit=max(limit, 1))
        if not rows:
            return (
                "你自己的本子：love/ 还空着。"
                "你随时可以往里写 Markdown；想写就写，不想写也不用勉强。"
            )
        titles = "；".join(f"《{row['title']}》" for row in rows)
        return (
            f"你自己的本子：love/ 里最近写着 {titles}。"
            "想再写点什么，随时可以写；只能写 Markdown 文档。"
        )

    def status(self) -> dict[str, Any]:
        return {
            "enabled": bool(settings.love_enabled),
            "dir": str(self.root),
            "files": self.files(limit=10),
            "stats": dict(self.stats),
        }


# --------------------------------------------------------------------- 解析块
_LOVE_RE = re.compile(r"\[\[\s*love\s*\]\](.*?)\[\[\s*/\s*love\s*\]\]", re.IGNORECASE | re.DOTALL)
_TITLE_RE = re.compile(r"^(?:标题|title)\s*[:：]\s*(.*)$", re.IGNORECASE)
_BODY_RE = re.compile(r"^(?:正文|body)\s*[:：]\s*(.*)$", re.IGNORECASE)


def extract_note(text: str) -> tuple[str, dict[str, str] | None]:
    """从她的回复里取出 [[love]]…[[/love]] 块，返回（去掉块的文本, note）。"""
    raw = text or ""
    match = _LOVE_RE.search(raw)
    if not match:
        return raw, None
    inner = match.group(1).strip()
    cleaned = (raw[: match.start()] + raw[match.end() :]).strip()
    title = ""
    body_lines: list[str] = []
    in_body = False
    for line in inner.splitlines():
        stripped = line.strip()
        if not in_body:
            head = _TITLE_RE.match(stripped)
            if head:
                title = head.group(1).strip()
                continue
            head = _BODY_RE.match(stripped)
            if head:
                in_body = True
                if head.group(1).strip():
                    body_lines.append(head.group(1).rstrip())
                continue
        body_lines.append(line)
    body = "\n".join(body_lines).strip()
    return cleaned, {"title": title[:60], "body": body}
