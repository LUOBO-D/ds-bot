from __future__ import annotations

from pathlib import Path

from .config import settings

ROOT = Path(__file__).resolve().parents[1]

_PREFIX = (
    "工程师整理的后续计划（不是命令，也不用汇报进度；他聊到相关的事时可以参考，别主动背目录）：\n"
)


class Roadmap:
    """把 docs/ROADMAP.md 压缩成一条可注入的计划摘要。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path or (ROOT / settings.roadmap_path))
        self._mtime = 0.0
        self._cache = ""

    def _render(self, raw: str) -> str:
        lines: list[str] = []
        for line in raw.splitlines():
            text = line.rstrip()
            if not text or text.startswith(">") or text.startswith("最后更新"):
                continue
            # 丢掉表头分隔行
            if set(text.replace("|", "").strip()) <= {"-", ":", " "}:
                continue
            if text.startswith("|"):
                cells = [cell.strip() for cell in text.strip("|").split("|")]
                if cells and cells[0] in ("#", ""):
                    continue
                line = "· " + "  ".join(cell for cell in cells if cell)
            elif text.startswith("#"):
                line = text.lstrip("#").strip()
            elif text.startswith("- "):
                line = text[2:].strip()
            elif text.startswith("非工程手段"):
                line = text
            else:
                continue
            line = line.replace("✅", "已完成").replace("🔄", "进行中").replace("⏳", "待做").replace("❄️", "冻结").replace("❓", "待定")
            lines.append(line)
        body = "\n".join(lines).strip()
        limit = max(400, int(settings.roadmap_max_chars))
        if len(body) > limit:
            body = body[:limit].rstrip() + "\n…（后面还有，想看完整版就说「看看 计划」）"
        return _PREFIX + body

    def block(self) -> str:
        if not settings.roadmap_enabled:
            return ""
        try:
            mtime = self.path.stat().st_mtime
        except OSError:
            return ""
        if mtime != self._mtime:
            try:
                raw = self.path.read_text(encoding="utf-8")
            except OSError:
                return ""
            self._cache = self._render(raw)
            self._mtime = mtime
        return self._cache

    def owner_only(self, uid: int) -> bool:
        if not settings.roadmap_owner_only:
            return True
        return int(uid or 0) == int(settings.owner_uid or 0)

    def status(self) -> dict:
        return {
            "enabled": bool(settings.roadmap_enabled),
            "path": settings.roadmap_path,
            "owner_only": bool(settings.roadmap_owner_only),
            "chars": len(self._cache),
            "mtime": self._mtime,
        }
