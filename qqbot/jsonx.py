"""模型输出的统一解析入口。

后台任务（日结、备忘、巩固、自省）都要模型吐 JSON，但真实输出经常：

- 外面包一层 ```json 围栏；
- 前后夹一段「好的，以下是……」；
- 被 max_tokens 截断，最后一个字符串没写完；
- 干脆什么都不返回。

过去每个模块各写一份 `_parse_json`（有的用贪婪正则 `{.*}`，截断时直接失败），
行为不一致。这里统一成三级降级：完整 JSON → 从第一个 `{` 起 raw_decode →
按字段名把截断的字符串捞出来。
"""

from __future__ import annotations

import json
import re
from typing import Any

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.S)
_ESCAPES = {"n": "\n", "t": "\t", "r": "\n", '"': '"', "\\": "\\", "/": "/"}


def strip_fence(text: str) -> str:
    """去掉 ```json ... ``` 围栏；没有围栏就原样返回。"""
    raw = str(text or "").strip()
    match = _FENCE_RE.search(raw)
    if match:
        return match.group(1).strip()
    if raw.startswith("```"):
        raw = raw.strip("`").strip()
        if raw[:4].lower() == "json":
            raw = raw[4:].strip()
    return raw


def parse_object(text: str) -> dict[str, Any]:
    """尽量把一个 JSON 对象解析出来；失败返回 {}。"""
    raw = strip_fence(text)
    if not raw:
        return {}
    try:
        data = json.loads(raw)
        if isinstance(data, dict):
            return data
    except Exception:  # noqa: BLE001
        pass
    # 前后夹了闲话：从每个 `{` 起逐个 raw_decode，直到有一个能解析成 dict
    decoder = json.JSONDecoder()
    pos = raw.find("{")
    while pos >= 0:
        try:
            obj, _ = decoder.raw_decode(raw, pos)
            if isinstance(obj, dict):
                return obj
        except Exception:  # noqa: BLE001
            pos = raw.find("{", pos + 1)
    return {}


def salvage_objects(text: str, key: str) -> list[dict[str, Any]]:
    """数组被截断时，把已经写完整的对象逐个捞回来（用于 episodes 这类长列表）。"""
    raw = strip_fence(text)
    idx = raw.find(f'"{key}"')
    if idx < 0:
        return []
    start = raw.find("[", idx)
    if start < 0:
        return []
    decoder = json.JSONDecoder()
    pos = start + 1
    out: list[dict[str, Any]] = []
    while pos < len(raw):
        while pos < len(raw) and raw[pos] in " \t\r\n,":
            pos += 1
        if pos >= len(raw) or raw[pos] == "]":
            break
        try:
            obj, end = decoder.raw_decode(raw, pos)
        except json.JSONDecodeError:
            break
        if isinstance(obj, dict):
            out.append(obj)
        pos = end
    return out


def salvage_string(text: str, keys: tuple[str, ...] = ("diary", "summary", "content")) -> str:
    """字符串字段被截断/JSON 非法时，逐字符把正文捞出来。

    三级：完整 JSON 取字段 → 截断的 JSON 字符串（处理转义） → 整段当正文。
    """
    raw = strip_fence(text)
    if not raw:
        return ""
    data = parse_object(raw)
    if isinstance(data, dict):
        for key in keys:
            value = data.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, list):
                joined = "\n\n".join(str(item) for item in value if str(item).strip())
                if joined.strip():
                    return joined.strip()
    pattern = re.compile(r'"(?:' + "|".join(re.escape(key) for key in keys) + r')"\s*:\s*"')
    match = pattern.search(raw)
    if match:
        body = raw[match.end():]
        out: list[str] = []
        i = 0
        while i < len(body):
            ch = body[i]
            if ch == "\\" and i + 1 < len(body):
                nxt = body[i + 1]
                if nxt in _ESCAPES:
                    out.append(_ESCAPES[nxt])
                    i += 2
                    continue
                if nxt == "u" and i + 5 < len(body):
                    try:
                        out.append(chr(int(body[i + 2:i + 6], 16)))
                        i += 6
                        continue
                    except ValueError:
                        pass
                out.append(nxt)
                i += 2
                continue
            if ch == '"':
                break
            out.append(ch)
            i += 1
        salvaged = "".join(out).strip()
        if len(salvaged) >= 15:
            return salvaged
    plain = raw.strip("{}[]\"' \n\r\t")
    if len(plain) >= 30 and not plain.startswith('"'):
        return plain
    return ""
