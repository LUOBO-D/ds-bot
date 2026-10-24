#!/usr/bin/env python
"""提交/发布前的密钥自检。

用法：
    python scripts/check_secrets.py                # 扫 git 跟踪的文本文件（默认）
    python scripts/check_secrets.py --staged       # 只扫本次 git add 的内容（适合 pre-commit）
    python scripts/check_secrets.py --history      # 扫全部提交里新增的行
    python scripts/check_secrets.py --path DIR     # 扫指定目录（含未跟踪文件，按 .gitignore 过滤）
    python scripts/check_secrets.py --json         # 机器可读输出
    python scripts/check_secrets.py --install-hook # 安装 .git/hooks/pre-commit

命中时退出码为 1，可用于 CI 或钩子。
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP_SUFFIX = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".pdf",
    ".zip", ".7z", ".rar", ".gz", ".bz2", ".xz", ".onnx", ".bin", ".pt",
    ".pth", ".safetensors", ".mp3", ".wav", ".mp4", ".ttf", ".otf", ".woff",
    ".woff2", ".pyc", ".db", ".sqlite", ".sqlite3", ".exe", ".dll", ".so",
}
MAX_BYTES = 1_500_000

PLACEHOLDER = re.compile(
    r"(你的|我的|xxxx|XXXX|sk-xxx|your[-_]?key|placeholder|<[^>]*>|\.\.\.|…|"
    r"changeme|redacted|example\.com|sk-\.\.\.|Bearer\s+\.\.\.)",
    re.I,
)

PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    ("deepseek/openai key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b"), "high"),
    ("volc/baidu key", re.compile(r"\b(?:ak|sk)-[A-Za-z0-9]{20,}\b"), "high"),
    ("google api key", re.compile(r"\bAIza[0-9A-Za-z_\-]{30,}\b"), "high"),
    ("api key 赋值", re.compile(r"(?i)\b([A-Z0-9_]*API_KEY|[A-Z0-9_]*ACCESS_TOKEN)\s*=\s*([\"']?)([^\s\"'#]+)\2"), "high"),
    ("bearer token", re.compile(r"(?i)\bBearer\s+([A-Za-z0-9_\-\.]{24,})"), "high"),
    ("私钥块", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----"), "high"),
    ("长十六进制串", re.compile(r"\b[0-9a-fA-F]{32,}\b"), "medium"),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b"), "high"),
]

QQ_CTX = re.compile(
    r"(?i)(qq|uin|user_id|owner_uid|allowlist|account|账号|号码|好友|目标|target)"
)
QQ_PATTERN = re.compile(r"(?<![\d.])([1-9]\d{7,10})(?![\d.])")
QQ_ALLOW = {"10001", "10002", "123456789"}

# 允许在源码里出现的正则片段（自身就包含 sk- 等字面量）
SOURCE_SELF = re.compile(r"^(?:scripts/check_secrets\.py|\.cache/)")

IGNORE_FILE = ROOT / ".secretsignore"


def ignore_patterns() -> list[str]:
    if not IGNORE_FILE.exists():
        return []
    lines = IGNORE_FILE.read_text(encoding="utf-8", errors="ignore").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.startswith("#")]


def is_text(path: Path) -> bool:
    if path.suffix.lower() in SKIP_SUFFIX:
        return False
    try:
        if path.stat().st_size > MAX_BYTES:
            return False
        chunk = path.read_bytes()[:4096]
    except OSError:
        return False
    if b"\x00" in chunk:
        return False
    try:
        chunk.decode("utf-8")
    except UnicodeDecodeError:
        try:
            chunk.decode("gbk")
        except UnicodeDecodeError:
            return False
    return True


def read_text(path: Path) -> str:
    data = path.read_bytes()
    for enc in ("utf-8", "gbk", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return ""


def entropy(text: str) -> float:
    if not text:
        return 0.0
    counts = {}
    for ch in text:
        counts[ch] = counts.get(ch, 0) + 1
    return -sum((n / len(text)) * math.log2(n / len(text)) for n in counts.values())


def mask(value: str) -> str:
    value = value.strip().strip("\"'")
    if len(value) <= 10:
        return value[:2] + "*" * max(1, len(value) - 2)
    return value[:6] + "*" * 6 + value[-2:]


def scan_line(line: str, *, qq: bool) -> list[tuple[str, str]]:
    hits: list[tuple[str, str]] = []
    for name, pattern, level in PATTERNS:
        for match in pattern.finditer(line):
            raw = match.group(3) if name == "api key 赋值" and match.lastindex and match.lastindex >= 3 else match.group(0)
            raw = raw.strip()
            if not raw or PLACEHOLDER.search(raw):
                continue
            if re.search(r"<[^>]*>", raw) or re.search(r"[\u4e00-\u9fff]", raw) or raw.startswith("$"):
                continue
            if name == "长十六进制串":
                if len(raw) < 32 or entropy(raw) < 2.5:
                    continue
                if re.fullmatch(r"[0-9a-f]{32}", raw) and raw.isdigit():
                    continue
            if name == "api key 赋值" and (not raw or not re.search(r"[A-Za-z0-9]", raw) or '' in raw):
                continue
            if name == "私钥块":
                tail = line[match.end():]
                if not re.search(r"[A-Za-z0-9+/=]{20,}", tail):
                    continue
            hits.append((level, f"{name}: {mask(raw)}"))
    if qq and QQ_CTX.search(line):
        for match in QQ_PATTERN.finditer(line):
            num = match.group(1)
            if num in QQ_ALLOW:
                continue
            hits.append(("medium", f"疑似 QQ 号: {num[:2]}****{num[-2:]}"))
    return hits


def iter_tracked() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, check=True
    ).stdout
    return [ROOT / item for item in out.decode("utf-8", "ignore").split("\x00") if item]


def iter_walk(base: Path) -> list[Path]:
    files: list[Path] = []
    for path in base.rglob("*"):
        if not path.is_file():
            continue
        rel = path.relative_to(ROOT).as_posix()
        parts = set(rel.split("/"))
        if parts & {".git", ".venv", "node_modules", "models", "napcat-qq", "napcat", "data", "logs", ".cache", "dist", "build"}:
            continue
        if rel.startswith(("tools/silk/", "services/onebot-qzone/node_modules")):
            continue
        ignored = subprocess.run(
            ["git", "check-ignore", "-q", rel], cwd=ROOT
        ).returncode
        if ignored == 0:
            continue
        files.append(path)
    return files


def scan_file(path: Path, *, qq: bool) -> list[dict[str, object]]:
    rel = path.relative_to(ROOT).as_posix() if path.is_relative_to(ROOT) else str(path)
    if SOURCE_SELF.search(rel) or not is_text(path):
        return []
    if any(pattern in rel for pattern in ignore_patterns()):
        return []
    if rel.startswith("tests/"):
        qq = False
    found: list[dict[str, object]] = []
    for line_no, line in enumerate(read_text(path).splitlines(), 1):
        if len(line) > 4000:
            continue
        seen: set[str] = set()
        for level, label in scan_line(line, qq=qq):
            key = label.split(":", 1)[-1].strip()
            if key in seen:
                continue
            seen.add(key)
            found.append({"file": rel, "line": line_no, "level": level, "label": label})
    return found


def scan_staged(*, qq: bool) -> list[dict[str, object]]:
    diff = subprocess.run(
        ["git", "diff", "--cached", "-U0", "--no-color"], cwd=ROOT,
        capture_output=True, text=True, errors="ignore",
    ).stdout
    found: list[dict[str, object]] = []
    current = ""
    for line in diff.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        body = line[1:]
        for level, label in scan_line(body, qq=qq):
            found.append({"file": current, "line": 0, "level": level, "label": label})
    return found


def scan_history(*, qq: bool) -> list[dict[str, object]]:
    log = subprocess.run(
        ["git", "log", "-p", "--no-color", "--all", "-U0"], cwd=ROOT,
        capture_output=True, text=True, errors="ignore",
    ).stdout
    found: list[dict[str, object]] = []
    current = ""
    for line in log.splitlines():
        if line.startswith("+++ b/"):
            current = line[6:]
            continue
        if not line.startswith("+") or line.startswith("+++"):
            continue
        body = line[1:]
        for level, label in scan_line(body, qq=qq):
            found.append({"file": current, "line": 0, "level": level, "label": label})
    return found


def install_hook() -> int:
    hook = ROOT / ".git" / "hooks" / "pre-commit"
    hook.write_text(
        "#!/bin/sh\n"
        "# 由 scripts/check_secrets.py --install-hook 生成\n"
        "python scripts/check_secrets.py --staged || {\n"
        '  echo "提交被拦下：检测到疑似密钥/QQ 号。确认无误可用 git commit --no-verify 跳过。"\n'
        "  exit 1\n"
        "}\n",
        encoding="utf-8",
        newline="\n",
    )
    hook.chmod(0o755)
    print(f"已安装钩子: {hook.relative_to(ROOT)}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="密钥 / QQ 号自检")
    parser.add_argument("--staged", action="store_true", help="只扫暂存区（pre-commit 用）")
    parser.add_argument("--history", action="store_true", help="扫全部提交新增行")
    parser.add_argument("--path", default="", help="扫指定目录（相对仓库根）")
    parser.add_argument("--json", action="store_true", help="JSON 输出")
    parser.add_argument("--no-qq", action="store_true", help="不检查 QQ 号")
    parser.add_argument("--install-hook", action="store_true", help="安装 pre-commit 钩子")
    args = parser.parse_args()

    if args.install_hook:
        return install_hook()

    qq = not args.no_qq
    if args.staged:
        found = scan_staged(qq=qq)
    elif args.history:
        found = scan_history(qq=qq)
    elif args.path:
        found = []
        for path in iter_walk((ROOT / args.path).resolve()):
            found.extend(scan_file(path, qq=qq))
    else:
        found = []
        for path in iter_tracked():
            found.extend(scan_file(path, qq=qq))

    if args.json:
        print(json.dumps(found, ensure_ascii=False, indent=2))
    else:
        if found:
            print(f"发现 {len(found)} 处疑似泄露：\n")
            for item in found:
                where = item["file"] if not item["line"] else f"{item['file']}:{item['line']}"
                print(f"  [{item['level']}] {where}  {item['label']}")
            print("\n确认是误报可写进 .secretsignore（每行一个路径子串），或对单个提交用 --no-verify。")
        else:
            print("检查通过：没有发现密钥或 QQ 号。")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
