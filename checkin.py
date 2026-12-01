"""QQ 群签到记分（本地秒回，不走 DeepSeek，不花钱）。

规则（v1，2026-11-20）：
- 群里 @机器人 发「签到」即打卡，每天一次，按北京时间日期算；
- 每天 +10 积分；连续签到从第 2 天起每天多 +2（第 2 天 +12，第 3 天 +14……），
  上限 +20（连续 6 天及以上每天 +20）；断签后连续天数清零，从 +10 重新算；
- 「积分」查自己的总积分 / 连续天数 / 累计天数；
- 「排行榜」看本群积分前 10 名；
- 积分按群分别记（group_openid + member_openid），私聊里签到记不了分。

存储：SQLite，checkin.db（与 bot.py 同目录），两张表：
- users：每人一行（总积分、连续天数、累计天数、最后签到日期）
- records：每天一条签到记录（防重复签到、备查）
"""
import re
import sqlite3
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "checkin.db"

BASE_POINTS = 10          # 每天基础分
STREAK_BONUS_PER_DAY = 2  # 连续每天多加的分
BONUS_CAP = 10            # 连续加分上限（每天最多 +20）
LEADERBOARD_SIZE = 10

_BJT = timezone(timedelta(hours=8))

_CHECKIN_WORDS = ("签到", "/签到", "打卡", "签到打卡")
_POINTS_WORDS = ("积分", "我的积分", "查积分", "查分", "多少分")
_RANK_WORDS = ("排行榜", "积分榜", "签到榜", "积分排行", "签到排行", "积分排行榜")


def _today() -> date:
    return datetime.now(_BJT).date()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS users ("
        " group_openid TEXT NOT NULL,"
        " member_openid TEXT NOT NULL,"
        " username TEXT NOT NULL DEFAULT '',"
        " total_points INTEGER NOT NULL DEFAULT 0,"
        " streak INTEGER NOT NULL DEFAULT 0,"
        " total_days INTEGER NOT NULL DEFAULT 0,"
        " last_date TEXT NOT NULL DEFAULT '',"
        " PRIMARY KEY (group_openid, member_openid))"
    )
    conn.execute(
        "CREATE TABLE IF NOT EXISTS records ("
        " group_openid TEXT NOT NULL,"
        " member_openid TEXT NOT NULL,"
        " date TEXT NOT NULL,"
        " points INTEGER NOT NULL,"
        " streak_after INTEGER NOT NULL,"
        " PRIMARY KEY (group_openid, member_openid, date))"
    )
    return conn


def _points_for_streak(streak: int) -> int:
    """连续第 streak 天的得分：10 + min((streak-1)*2, 10)。"""
    return BASE_POINTS + min((streak - 1) * STREAK_BONUS_PER_DAY, BONUS_CAP)


def do_checkin(group_openid: str, member_openid: str, username: str,
               today: date | None = None) -> str:
    """记一次签到，返回要回复的文字。today 仅供单测注入，平时传 None。"""
    name = username or "你"
    today = today or _today()
    today_s = today.isoformat()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT total_points, streak, total_days, last_date FROM users"
            " WHERE group_openid=? AND member_openid=?",
            (group_openid, member_openid),
        ).fetchone()
        if row:
            total_points, streak, total_days, last_date = row
            if last_date == today_s:
                return (f"{name} 今天已经签过到了，明天再来～\n"
                        f"目前总积分 {total_points} 分，连续签到 {streak} 天。")
            if last_date == (today - timedelta(days=1)).isoformat():
                streak += 1
            else:
                streak = 1
            total_days += 1
        else:
            total_points, streak, total_days = 0, 1, 1
        points = _points_for_streak(streak)
        total_points += points
        conn.execute(
            "INSERT OR REPLACE INTO users"
            " (group_openid, member_openid, username, total_points, streak,"
            "  total_days, last_date) VALUES (?,?,?,?,?,?,?)",
            (group_openid, member_openid, name, total_points, streak,
             total_days, today_s),
        )
        conn.execute(
            "INSERT OR REPLACE INTO records"
            " (group_openid, member_openid, date, points, streak_after)"
            " VALUES (?,?,?,?,?)",
            (group_openid, member_openid, today_s, points, streak),
        )
        conn.commit()
        bonus = f"（连续 {streak} 天）" if streak > 1 else ""
        return (f"✅ 签到成功！{name} 今天 +{points} 积分{bonus}，"
                f"累计签到 {total_days} 天，总积分 {total_points} 分。"
                f"明天再来，连续签到有加分～")
    finally:
        conn.close()


def get_points(group_openid: str, member_openid: str, username: str) -> str:
    name = username or "你"
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT total_points, streak, total_days, last_date FROM users"
            " WHERE group_openid=? AND member_openid=?",
            (group_openid, member_openid),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return f"{name} 还没签到过，在群里 @我 发「签到」开始打卡吧～"
    total_points, streak, total_days, last_date = row
    return (f"📊 {name}：总积分 {total_points} 分｜"
            f"连续签到 {streak} 天｜累计签到 {total_days} 天"
            f"（上次签到 {last_date}）")


def get_leaderboard(group_openid: str, limit: int = LEADERBOARD_SIZE) -> str:
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT username, total_points, streak, total_days FROM users"
            " WHERE group_openid=? ORDER BY total_points DESC, total_days DESC"
            " LIMIT ?",
            (group_openid, limit),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return "本群还没有人签到，快来当第一个～ 在群里 @我 发「签到」就行。"
    lines = ["🏆 本群积分榜："]
    for i, (username, total_points, streak, total_days) in enumerate(rows, 1):
        lines.append(
            f"{i}. {username or '匿名'} {total_points} 分"
            f"（连续 {streak} 天，累计 {total_days} 天）"
        )
    return "\n".join(lines)


def route(text: str, group_openid: str = "", member_openid: str = "",
          username: str = "") -> str | None:
    """签到相关指令返回回复文字，不是签到指令返回 None（交给原有逻辑）。"""
    t = re.sub(r"[。！!~～\s]+$", "", (text or "").strip())
    if t in _CHECKIN_WORDS:
        if not group_openid:
            return "签到要在群里 @我 发「签到」才行，私聊里记不了分～"
        return do_checkin(group_openid, member_openid, username)
    if t in _POINTS_WORDS:
        if not group_openid:
            return "积分是按群记的，在群里 @我 发「积分」查看。"
        return get_points(group_openid, member_openid, username)
    if t in _RANK_WORDS:
        if not group_openid:
            return "排行榜是按群记的，在群里 @我 发「排行榜」查看。"
        return get_leaderboard(group_openid)
    return None
