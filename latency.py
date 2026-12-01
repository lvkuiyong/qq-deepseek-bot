"""回复耗时统计（2026-12-01）。

只用标准库。按 history_key（group_<id> / c2c_<id>）记到 latency.json：
上一次回复的耗时 last_seconds、种类 last_kind（text/image）、用户上一条
原文前 30 字 last_text，以及平均耗时 avg_seconds、累计条数 count、
更新时间 updated_at。

起点：文字路径用 botpy 消息的 message.timestamp（用户发消息的时间），
收不到/解析失败时回退到收到消息时的 time.time()；图片路径用收到消息时的时间。
终点：回复真正 post_* 发出去之后的时间。elapsed = 发完时间 - 起点。

写文件用“写临时文件再改名（os.replace）”，防并发/半截写入损坏。
"""

import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

_BASE_DIR = Path(__file__).resolve().parent
_LATENCY_FILE = _BASE_DIR / "latency.json"

_BEIJING = timezone(timedelta(hours=8))


def _now_iso() -> str:
    return datetime.now(_BEIJING).isoformat(timespec="seconds")


def _load_all() -> dict:
    try:
        with open(_LATENCY_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_all(data: dict) -> None:
    """写临时文件再改名，原子替换，防半截写入。"""
    tmp = _LATENCY_FILE.with_suffix(f".json.tmp.{os.getpid()}")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, _LATENCY_FILE)
    except Exception:
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass


def record(history_key: str, seconds: float, kind: str = "text", text: str = "") -> dict | None:
    """记一条回复耗时。seconds 为端到端秒数，kind 为 text/image。

    返回更新后的该 key 记录；history_key 为空或 seconds 非法时返回 None。
    """
    if not history_key or not isinstance(seconds, (int, float)):
        return None
    try:
        seconds = round(float(seconds), 1)
    except Exception:
        return None
    if seconds < 0 or seconds > 3600:
        return None
    kind = "image" if kind == "image" else "text"
    data = _load_all()
    prev = data.get(history_key) or {}
    count = int(prev.get("count") or 0) + 1
    prev_avg = float(prev.get("avg_seconds") or 0.0)
    avg = round((prev_avg * (count - 1) + seconds) / count, 1) if count else seconds
    rec = {
        "last_seconds": seconds,
        "last_kind": kind,
        "last_text": (text or "")[:30],
        "avg_seconds": avg,
        "count": count,
        "updated_at": _now_iso(),
    }
    data[history_key] = rec
    _save_all(data)
    return rec


def get_last(history_key: str) -> dict | None:
    """取某群/某单聊的上一次回复耗时记录，没有返回 None。"""
    if not history_key:
        return None
    return _load_all().get(history_key)


def _kind_note(kind: str) -> str:
    if kind == "image":
        return "图片要先生成再发回来，所以比文字慢得多，这是正常的。"
    return "文字是直接调 DeepSeek，一般 2-3 秒。"


def format_last(history_key: str = "") -> str:
    """把上一次耗时格式化成一句给群里看的回答。

    有记录：说清上一条原文和耗时；没有记录：说明这是第一条，还没有记录。
    不编数字——没有记录就是没有。
    """
    rec = get_last(history_key) if history_key else None
    if not rec:
        return "这是你问我的第一条，还没有上一条的耗时记录，你再发一条我就能记下来了。"
    text = rec.get("last_text") or ""
    seconds = rec.get("last_seconds")
    kind = rec.get("last_kind") or "text"
    if text:
        head = f"上一条“{text}”，我从收到到发出去花了约 {seconds} 秒。"
    else:
        head = f"上一条我从收到到发出去花了约 {seconds} 秒。"
    return head + _kind_note(kind)


def format_stats(history_key: str = "") -> str:
    """本群/本聊的耗时统计：上次耗时、平均耗时、共记了几条。"""
    rec = get_last(history_key) if history_key else None
    if not rec:
        return "这里还没有耗时记录，你再发一条消息我就能开始记了。"
    kind = "图片" if rec.get("last_kind") == "image" else "文字"
    lines = [
        "耗时统计：",
        f"上次：约 {rec.get('last_seconds')} 秒（{kind}）",
        f"平均：约 {rec.get('avg_seconds')} 秒",
        f"共记了 {rec.get('count')} 条",
    ]
    if rec.get("last_text"):
        lines.append(f"上一条：{rec.get('last_text')}")
    return "\n".join(lines)


def parse_message_timestamp(value) -> float | None:
    """解析 botpy 的 message.timestamp，返回 epoch 秒，解析失败返回 None。

    接受：epoch 数字/数字字符串、ISO 8601 字符串（带 Z 或 +08:00 等时区，
    也接受无时区的，默认当北京时间）。
    """
    if value is None:
        return None
    try:
        if isinstance(value, (int, float)):
            return float(value)
        s = str(value).strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            pass
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_BEIJING)
        return dt.timestamp()
    except Exception:
        return None


def message_start_time(message) -> float:
    """取一条消息的起点时间：message.timestamp，失败回退 time.time()。"""
    ts = parse_message_timestamp(getattr(message, "timestamp", None))
    return ts if ts is not None else time.time()
