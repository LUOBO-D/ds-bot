"""聊天里的「看一眼」：把主人点名的查看，变成真的读文件。

和 selfreview 的分工：
- 这里只读**主人点名的具体目标**（角色卡、某个文件、某段代码），秒级返回，
  内容作为「[读取] …」块注入当轮回复；
- 整仓复盘仍然走 selfreview（分钟级、给提案、夜里自动跑）。

只读边界与 selfreview 保持一致：仓库内、敏感文件与二进制一律不给看；
这里只读，不写、不执行、不联网。
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from .config import ROOT
from .personas import current as current_persona

log = logging.getLogger("qqbot.reader")

_MAX_LINES = 120
_MAX_LIST = 40
_MAX_CHARS = 6000
_MAX_BYTES = 512 * 1024

_DENY_DIRS = {
    ".git",
    ".venv",
    "venv",
    "node_modules",
    "__pycache__",
    "data",
    "logs",
    "audio",
    ".qzone",
    "dist",
    "build",
    ".tmp_test",
}
_DENY_NAMES = {".env", ".env.local", "friends.json", ".secretsignore"}
_DENY_EXTS = {
    ".db",
    ".sqlite",
    ".sqlite3",
    ".pyc",
    ".pyo",
    ".pem",
    ".key",
    ".p12",
    ".zip",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
    ".ico",
    ".mp3",
    ".wav",
    ".silk",
    ".amr",
    ".log",
    ".bundle",
}

# 「看看/看下/读一下/打开 + 目标」
_READ_RE = re.compile(
    r"^(?:帮我)?(?:看看|看下|看一下|瞅瞅|瞧瞧|读一下|读读|查看|打开)\s*(.+)$"
)
_RANGE_HEAD_RE = re.compile(r"^(.*?)\s*(?:的)?\s*前\s*(\d+)\s*行$")
_RANGE_LINE_RE = re.compile(r"^(.*?)\s*第?\s*(\d+)\s*[-~到]\s*(\d+)\s*行?$")

# 名字 → (类型, 相对路径)。{persona} 会换成当前角色名。
_ALIASES: dict[str, tuple[str, str]] = {
    "角色卡": ("file", "assets/personas/{persona}.md"),
    "人设卡": ("file", "assets/personas/{persona}.md"),
    "人格卡": ("file", "assets/personas/{persona}.md"),
    "你的角色卡": ("file", "assets/personas/{persona}.md"),
    "配置": ("file", ".env.example"),
    "配置示例": ("file", ".env.example"),
    "readme": ("file", "README.md"),
    "说明": ("file", "README.md"),
    "计划": ("file", "docs/ROADMAP.md"),
    "后续计划": ("file", "docs/ROADMAP.md"),
    "路线图": ("file", "docs/ROADMAP.md"),
    "roadmap": ("file", "docs/ROADMAP.md"),
    "目录": ("dir", "."),
    "根目录": ("dir", "."),
}

# 整仓诉求交给 selfreview，这里不抢
_REVIEW_WORDS = ("工程", "项目", "整个仓库", "整个项目", "全部代码")


class RepoReader:
    """只读的仓库查看器：给一个句子，还一个可注入的文本块。"""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root or ROOT).resolve()

    def handle(self, text: str, *, persona: str | None = None) -> str:
        """命中查看句式就返回注入块；没命中返回空串（不打扰普通聊天）。"""
        raw = " ".join(str(text or "").split())
        match = _READ_RE.match(raw)
        if not match:
            return ""
        target = match.group(1).strip().strip("。！？!?，,、")
        if not target:
            return "[读取失败] 你想让我看哪个？可以说「看看 角色卡」或「看看 qqbot/brain.py」"
        if any(word in target for word in _REVIEW_WORDS):
            return ""
        if not self._looks_like_target(target):
            # 「看看你」「看看这个」是在撒娇，不是要读文件
            return ""
        return self._look(target, persona=persona)

    @staticmethod
    def _looks_like_target(target: str) -> bool:
        if target in _ALIASES or target.lower() in _ALIASES:
            return True
        if target.split("/")[0] in _DENY_DIRS or target.split("/")[-1] in _DENY_NAMES:
            return True
        if "/" in target or "\\" in target or "." in target or "行" in target:
            return True
        return target.strip("/").lower() in {"qqbot", "docs", "assets", "scripts", "services"}

    # ---- 内部 ----

    def _look(self, target: str, *, persona: str | None) -> str:
        start: int | None = None
        end: int | None = None
        match = _RANGE_HEAD_RE.match(target)
        if match:
            target, end = match.group(1).strip(), int(match.group(2))
            start = 1
        else:
            match = _RANGE_LINE_RE.match(target)
            if match:
                target = match.group(1).strip()
                start, end = int(match.group(2)), int(match.group(3))

        slug = (persona or current_persona() or "default").strip()
        rel = target
        kind = "file"
        for key, (alias_kind, alias_path) in _ALIASES.items():
            if target.lower() in (key, key.lower()):
                kind, rel = alias_kind, alias_path.format(persona=slug)
                break

        path = self._resolve(rel)
        if path is None:
            return f"[读取失败] 这个路径不允许查看，或者不在仓库里：{rel}"
        if kind == "dir" or path.is_dir():
            return self._listing(path)
        if not path.exists():
            return f"[读取失败] 仓库里没有找到 {rel}"
        if not path.is_file():
            return f"[读取失败] {rel} 不是普通文件"
        return self._read(path, start, end)

    def _resolve(self, rel: str) -> Path | None:
        rel = str(rel or "").strip().strip("\"'")
        if not rel:
            return None
        candidate = Path(rel)
        if candidate.is_absolute():
            return None
        parts = [part for part in candidate.parts if part not in ("", ".")]
        if any(part == ".." for part in parts):
            return None
        if any(part.lower() in _DENY_DIRS for part in parts):
            return None
        name = parts[-1] if parts else ""
        if name.lower() in _DENY_NAMES:
            return None
        if candidate.suffix.lower() in _DENY_EXTS:
            return None
        path = (self.root / candidate).resolve()
        try:
            path.relative_to(self.root)
        except ValueError:
            return None
        return path

    def _read(self, path: Path, start: int | None, end: int | None) -> str:
        try:
            if path.stat().st_size > _MAX_BYTES:
                return f"[读取失败] {path.name} 太大了（超过 512KB），我没法整个看"
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError as exc:
            return f"[读取失败] 读 {path.name} 出错了：{exc}"
        total = len(lines)
        if not total:
            return f"[读取] {self._rel(path)}（空文件）"
        first = max(1, start or 1)
        last = min(total, end or (first + _MAX_LINES - 1))
        if last < first:
            return f"[读取失败] 行号不对：{first}-{last}，这个文件一共 {total} 行"
        body: list[str] = []
        used = 0
        for number in range(first, last + 1):
            line = f"{number:>4}| {lines[number - 1]}"
            used += len(line) + 1
            if used > _MAX_CHARS:
                body.append(f"    …（后面还有，先说看到这儿）")
                break
            body.append(line)
        head = f"[读取] {self._rel(path)}（第 {first}-{last} 行 / 共 {total} 行）"
        return head + "\n" + "\n".join(body)

    def _listing(self, path: Path) -> str:
        try:
            entries = sorted(path.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
        except OSError as exc:
            return f"[读取失败] 列目录出错了：{exc}"
        names: list[str] = []
        for entry in entries[: _MAX_LIST + 1]:
            if entry.name in _DENY_DIRS or entry.name in _DENY_NAMES:
                continue
            if entry.suffix.lower() in _DENY_EXTS:
                continue
            names.append(entry.name + ("/" if entry.is_dir() else ""))
        shown = names[:_MAX_LIST]
        more = "…" if len(names) > _MAX_LIST else ""
        head = f"[读取] {self._rel(path) or '.'}/（目录，共 {len(names)} 项）"
        return head + "\n" + "\n".join(f"  {name}" for name in shown) + (f"\n  {more}" if more else "")

    def _rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return path.name
