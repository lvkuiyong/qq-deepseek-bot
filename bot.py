"""
QQ 机器人：QQ 开放平台 + DeepSeek 直连（Python）

基于 QQ 开放平台 WebSocket 模式，不需要公网回调地址。

SDK: qq-botpy-v2（兼容原版 botpy 写法，import botpy）
  pip install qq-botpy-v2
  文档：https://bot.q.qq.com/wiki/develop/api-v2/

配置方式（不要把真实 Secret 写进代码）：
  1. 复制 .env.example 为 .env，填入你的 AppID / AppSecret / DeepSeek Key
  2. 或直接设环境变量 QQBOT_APP_ID / QQBOT_APP_SECRET / DEEPSEEK_API_KEY
  3. 运行：python bot.py

模式（BOT_MODE，默认 deepseek）：
  - deepseek：文字聊天直接调 DeepSeek API 秒回；要图请求默认关闭，
    需自接图片后端才开启，见 docs/image-backend.md
  - local：全部本地回复，不调 DeepSeek

注意：
- AppSecret 和 DeepSeek Key 是密钥，不要发给别人、不要截图、不要提交到公开仓库。
- 在 q.qq.com 后台要先开好订阅（Intents）：
  群聊 @消息和单聊消息对应 public_messages=True
  频道 @消息对应 public_guild_messages=True
  没开订阅会收不到消息。
- 个人主体：只能加自己是群主 / 管理员的群，先在沙箱里加自己的 QQ / 测试群测通。
"""

import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

# WebSocket 代理: aiohttp 只认 ws_proxy / wss_proxy 环境变量, 不认 https_proxy,
# 而 QQ 网关是 wss://api.sgroup.qq.com, 不设就会直连失败。
# 有 https_proxy 时自动补上, 在你自己电脑上没有代理时这段什么都不做。
if os.environ.get("https_proxy") and not os.environ.get("wss_proxy"):
    os.environ["wss_proxy"] = os.environ["https_proxy"]
    os.environ["WSS_PROXY"] = os.environ["https_proxy"]
if os.environ.get("http_proxy") and not os.environ.get("ws_proxy"):
    os.environ["ws_proxy"] = os.environ["http_proxy"]
    os.environ["WS_PROXY"] = os.environ["http_proxy"]
if os.environ.get("HTTPS_PROXY") and not os.environ.get("wss_proxy"):
    os.environ["wss_proxy"] = os.environ["HTTPS_PROXY"]
    os.environ["WSS_PROXY"] = os.environ["HTTPS_PROXY"]
if os.environ.get("HTTP_PROXY") and not os.environ.get("ws_proxy"):
    os.environ["ws_proxy"] = os.environ["HTTP_PROXY"]
    os.environ["WS_PROXY"] = os.environ["HTTP_PROXY"]

# 简单读 .env, 不依赖 python-dotenv 也能跑
if os.path.exists(".env"):
    for line in open(".env", encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))

import botpy
from botpy.message import C2CMessage, GroupMessage, Message

import checkin  # 群签到记分：SQLite 本地存，不走 DeepSeek

# 轻量升级 2026-12-01：内容安全 + Trafilatura 正文抓取（独立模块，bot.py 只 import 调用）
import article as _article_mod
from safety import (
    REFUSAL as _SAFETY_REFUSAL,
    check_input as _safety_check_input,
    check_output as _safety_check_output,
    log_block as _safety_log_block,
)

# 回复耗时统计 2026-12-01（独立模块 latency.py，bot.py 只 import 调用）
import latency as _latency_mod


def _record_latency(history_key: str, start: float, kind: str = "text", text: str = "") -> None:
    """记一次端到端回复耗时：起点是用户发消息的时间，终点是现在（刚发出去）。
    失败只记日志，绝不能影响正常回复。"""
    try:
        if not history_key or not start:
            return
        _latency_mod.record(history_key, time.time() - float(start), kind=kind, text=text or "")
    except Exception as e:
        log.warning(f"记耗时失败: {e}")

# 代理修复：botpy 用的 aiohttp 默认不读代理环境变量，在需要走代理的环境里
# 会直连失败。强制让所有 aiohttp.ClientSession 默认 trust_env=True，
# 就能走系统代理；没有代理的环境里这段什么都不做。
try:
    import aiohttp

    _orig_session_init = aiohttp.ClientSession.__init__

    def _patched_session_init(self, *args, **kwargs):
        kwargs.setdefault("trust_env", True)
        return _orig_session_init(self, *args, **kwargs)

    aiohttp.ClientSession.__init__ = _patched_session_init
except Exception:
    pass

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
log = logging.getLogger("qqbot")

# 机器人名字：群里 @的名字、自我介绍、打招呼里用的名字都从这里取，
# 在 .env 里改 BOT_NAME 即可，不用改代码。
BOT_NAME = os.environ.get("BOT_NAME", "Test").strip() or "Test"

# ---- 回复模式 ----
# BOT_MODE=deepseek（默认）：文字聊天由机器人程序直接调 DeepSeek API 秒回
#   （需要 .env 里有 DEEPSEEK_API_KEY）；要图请求默认关闭，需自接图片后端，
#   见 docs/image-backend.md。
# BOT_MODE=local：全部本地回复，不调 DeepSeek。
BOT_MODE = os.environ.get("BOT_MODE", "deepseek").strip().lower()
if BOT_MODE not in ("deepseek", "local"):
    BOT_MODE = "deepseek"
BASE_DIR = Path(__file__).resolve().parent


def is_image_request(t: str) -> bool:
    """要图请求：默认关闭，需自接图片后端（见 docs/image-backend.md）。"""
    return any(k in t for k in ("来张", "发张", "来一张", "发一张", "图片", "画个", "发图", "来个图", "你的形象"))


def is_simple_command(t: str) -> bool:
    """简单指令本地秒回，不走大模型。"""
    if not t:
        return True
    if t in ("/help", "帮助", "help", "/hlep", "/halp", "/hep", "/ping", "ping",
             "你好", "hello", "hi", "你好呀", "你好啊", "大家好", "嗨",
             "谢谢", "谢谢你", "感谢", "再见", "拜拜", "晚安",
             "签到", "/签到", "打卡", "签到打卡",
             "积分", "我的积分", "查积分", "查分", "多少分",
             "排行榜", "积分榜", "签到榜", "积分排行", "签到排行", "积分排行榜"):
        return True
    if t.startswith("复读"):
        return True
    if any(k in t for k in ("打个招呼", "给大家打个招呼", "打招呼")):
        return True
    return False


def clean_text(text: str) -> str:
    """去掉 @机器人 的部分, 只留用户说的内容。"""
    if not text:
        return ""
    # QQ @格式是 <@一串十六进制>，不是 <@!数字>，两种都要去掉；
    # 另外去掉文字版的 @机器人名字
    text = re.sub(r"<@!?[A-Za-z0-9]+>", "", text)
    text = re.sub(rf"@{re.escape(BOT_NAME)}\s*", "", text)
    return text.strip()


# ---- 对话上下文 ----
# 每个群 / 每个单聊单独记最近 10 轮对话, 存 history/<key>.json,
# 超过 1 小时没说话就清空, 避免把很久以前的话题接回来。
# DeepSeek 每次调用都把这段历史一起发过去, 这样“你写个经典的”
# 才能接上上一句的“写段 DP 代码”, 而不是当成讲故事。
HISTORY_DIR = BASE_DIR / "history"
HISTORY_DIR.mkdir(parents=True, exist_ok=True)
# 已处理过的群消息 id，用于全量 + @ 双事件去重，避免同一条回两次
_seen_msg_ids: set = set()


def _history_path(key: str) -> Path:
    safe = re.sub(r"[^A-Za-z0-9_-]", "_", key or "default")[:64]
    return HISTORY_DIR / f"{safe}.json"


def _load_history_data(key: str) -> dict:
    try:
        data = json.loads(_history_path(key).read_text(encoding="utf-8"))
        # 超过 1 小时没说话就清空
        if data.get("ts") and int(time.time()) - int(data["ts"]) > 3600:
            return {"ts": int(time.time()), "turns": [], "context": []}
        return data
    except Exception:
        return {"ts": int(time.time()), "turns": [], "context": []}


def _load_history(key: str) -> list:
    return _load_history_data(key).get("turns", [])[-20:]


def _load_group_context(key: str) -> list:
    return _load_history_data(key).get("context", [])[-10:]


def _prune_dir(d: Path, keep: int = 50):
    """history/last_news 上限：超过 keep 个文件就删最旧的，防止无限增长。"""
    try:
        files = sorted(
            (p for p in Path(d).glob("*.json") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
        )
        if len(files) > keep:
            for p in files[:-keep]:
                p.unlink(missing_ok=True)
            log.info(f"清理目录 {d}：删 {len(files) - keep} 个最旧文件，剩 {keep} 个")
    except Exception as e:
        log.warning(f"清理目录失败 {d}: {e}")


def _save_history(key: str, turns: list):
    try:
        data = _load_history_data(key)
        data["ts"] = int(time.time())
        data["turns"] = turns[-20:]
        _history_path(key).write_text(
            json.dumps(data, ensure_ascii=False),
            encoding="utf-8",
        )
        _prune_dir(HISTORY_DIR)
    except Exception as e:
        log.warning(f"保存上下文失败: {e}")


def _record_group_context(group_openid: str, sender_name: str, text: str):
    """全量模式：只记群里没 @机器人的话当上下文，不回复。
    存到 history/group_<openid>.json 的 context 里，最近 10 条。"""
    if not text or len(text) > 500:
        return
    key = f"group_{group_openid}"
    try:
        data = _load_history_data(key)
        ctx = data.get("context", [])[-10:]
        ctx.append({"sender": sender_name or "", "text": text, "ts": int(time.time())})
        data["context"] = ctx[-10:]
        data["ts"] = int(time.time())
        _history_path(key).write_text(
            json.dumps(data, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception as e:
        log.warning(f"记录群上下文失败: {e}")


def _ask_ai(text: str, history_key: str = "") -> str | None:
    """如果配了 DeepSeek Key, 就走大模型; 没配返回 None, 用本地回复。
    Key 放环境变量 DEEPSEEK_API_KEY, 别写进代码。
    history_key 为群 OpenID 或单聊 OpenID, 用于带上最近对话上下文。"""
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        return None
    try:
        import urllib.request as _req

        # 要代码 / 全文时放宽字数, 给完整内容不要截断; 平时简短
        is_code = any(k in text for k in ("代码", "写段", "写个", "函数", "算法", "DP", "dp", "程序", "实现"))
        is_long = any(k in text for k in ("全文", "背诵", "背个", "长文", "全部", "完整"))
        # 告诉 DeepSeek 今天日期和现在时间，否则它会凭空编一个时间（比如把 16:32 说成 15:02）
        try:
            import datetime as _dt
            _now = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8)))
            _today = _now.strftime("%Y年%m月%d日 %H:%M，星期") + "一二三四五六日"[_now.weekday()]
        except Exception:
            _today = ""
        system = (
            f"你是 QQ 群里的机器人 {BOT_NAME}，说话简短、友好、有点幽默，用简体中文。"
            f"今天是 {_today}（北京时间），回答时间、日期相关问题时用这个时间，不要自己编时间。"
            "实时数据铁律：用户问天气、股价、时事、新闻、搜索、现在几点时，必须调用对应工具拿数据，"
            "绝不能凭记忆、常识或训练数据编一个大概数字、温度或股价；"
            "工具返回了数据就按数据回答，工具返回没有查到就如实说这次没查到、让用户稍后再试，"
            "不要说“得看行情软件”“换个关键词”这种推脱的话，也不要编一个“大概”糊弄过去。"
            "搜索结果只有标题和来源，没有正文，这是正常的，不要向用户道歉说“正文没抓到”，"
            "也不要反复搜同一关键词；用户要看某条详情时，用 fetch_article 按序号抓正文；"
            "抓不到正文就直说一次，给标题、来源和多家报道摘要，不要循环问要不要换关键词、要不要再搜一轮；"
            "绝对不要问用户“要不要再试一次”“要不要换个关键词”“要哪条我再试抓”这类话，"
            "给完你能给的信息就停，不要把用户当测试员；"
            "用户说“继续搜/换”时，如果已经搜过同一主题，直接用已有结果回答，不要再调搜索工具。"
            "平时回复控制在 120 字以内; 要写代码时给完整可运行代码, 用 ``` 包起来, 配一句简短说明, 代码不要截断。"
            "用户要全文 / 背诵 / 长文时, 必须发完整内容, 不要省略、不要截断、不要只发一半, 也不要用 ``` 把古文包起来。"
            "记住上文, 用户说“经典的 / 继续 / 再来一个”时, 要接上上文的话题, 不要另起一个无关话题。"
        )
        history = _load_history(history_key) if history_key else []
        # 群全量上下文：最近群里没 @机器人的话，仅供参考，不是直接问你的
        group_ctx = _load_group_context(history_key) if history_key.startswith("group_") else []
        if group_ctx:
            ctx_lines = "\n".join(
                f"- {c.get('sender') or '群友'}：{c.get('text')}" for c in group_ctx[-6:]
            )
            system += f"\n\n群里最近在聊（仅供参考，不是直接问你的话）：\n{ctx_lines}"
        # 成熟做法：Function Calling，让模型自己决定要不要查实时数据，
        # 而不是靠关键词匹配（“天气”“股价”这种硬编码，一换说法就失效，
        # 多城市、带修饰词的问法也处理不了）。
        # 工具定义用 OpenAI 兼容格式，DeepSeek 完全支持。
        tools = [
            {"type": "function", "function": {
                "name": "get_weather",
                "description": "查实时天气。用户问天气时调用，cities 是城市名列表，支持一次问多个城市，如 [\"纽约\", \"旧金山\"]。",
                "parameters": {"type": "object", "properties": {"cities": {"type": "array", "items": {"type": "string"}, "description": "城市名列表"}}},
                "required": ["cities"]}},
            {"type": "function", "function": {
                "name": "get_stock_price",
                "description": "查实时股价。用户问股价、股票、行情时调用，query 是股票名或代码，如 \"英伟达\"、\"NVDA\"、\"特斯拉\"。",
                "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "股票名或代码"}}},
                "required": ["query"]}},
            {"type": "function", "function": {
                "name": "search_news",
                "description": "查今日时事新闻。用户问今天时事、今日新闻、今天大事、今日头条时调用，query 传空字符串返回今日头条；只有用户给了具体关键词（如 APEC、AI、美股）才传关键词。",
                "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "可选关键词，如 APEC；问今日头条/今天大事时传空字符串"}}}}},
            {"type": "function", "function": {
                "name": "search_web",
                "description": "通用联网搜索。用户问实时信息、议程、最新进展等需要联网查的内容时调用，如 APEC议程、英伟达最新财报。",
                "parameters": {"type": "object", "properties": {"query": {"type": "string", "description": "搜索关键词"}}},
                "required": ["query"]}},
            {"type": "function", "function": {
                "name": "get_current_time",
                "description": "查现在时间。用户问现在几点、今天几号、今天星期几时调用。",
                "parameters": {"type": "object", "properties": {}}}},
            {"type": "function", "function": {
                "name": "fetch_article",
                "description": "抓新闻正文。用户说“第一条/第五条/展开第X条/看详情/详细说说第X条”时调用，index 是上次新闻列表里的第几条（1-5）。搜索只给标题，正文要靠这个工具去原文抓。",
                "parameters": {"type": "object", "properties": {"index": {"type": "integer", "description": "上次新闻列表里的序号，1-5"}}},
                "required": ["index"]}},
        ]
        messages = [{"role": "system", "content": system}]
        messages.extend(history)
        messages.append({"role": "user", "content": text})
        # 第一次调用：让模型决定要不要用工具
        body = _call_deepseek(api_key, messages, tools, 2000 if (is_code or is_long) else 500)
        if not body:
            return None
        msg = body["choices"][0]["message"]
        tool_calls = msg.get("tool_calls") or []
        # 兜底：模型没调工具，但问题明显是实时问题（天气/股价/时事/时间/第X条），
        # 说明模型偷懒了，手动补调一次工具再让它组织答案，不要直接放行。
        if not tool_calls:
            _realtime = None
            # “第X条/看详情”：直接按上次新闻列表抓正文，不用再搜
            # 序号格式包括 第三 / 第三条 / 第3条 / 展开第三
            import re as _re2
            _m = _re2.search(r"(?:展开|看|讲讲|说说)?第?([一二三四五12345])(条|个|则)?", text)
            if _m and len(text.strip()) <= 8:
                _cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}
                _idx = _cn.get(_m.group(1)) or int(_m.group(1))
                _realtime = ("fetch_article", {"index": _idx})
            elif "天气" in text:
                _realtime = ("get_weather", {"cities": _parse_cities(text) or [text]})
            elif any(k in text for k in ("股价", "股票", "行情")):
                _realtime = ("get_stock_price", {"query": text})
            elif any(k in text for k in ("时事", "今日新闻", "今天的新闻", "今日时事", "今天大事", "今日大事", "今日头条", "今天头条", "热点", "要闻")):
                _realtime = ("search_news", {"query": ""})
            elif any(k in text for k in ("现在时间", "现在几点", "几点了", "今天几号", "今天星期几")):
                _realtime = ("get_current_time", {})
            if _realtime:
                try:
                    _fname, _fargs = _realtime
                    _result = _run_tool(_fname, _fargs, history_key=history_key)
                    messages.append({"role": "assistant", "content": "我去查一下实时数据。"})
                    messages.append({"role": "user", "content": f"工具返回：{_result}。请根据这个结果回答我刚才的问题，不要编数据。"})
                    body2 = _call_deepseek(api_key, messages, None, 500)
                    if body2:
                        reply = (body2["choices"][0]["message"].get("content") or "").strip()
                        # 内容安全（输出层）：命中不回原文、不记历史
                        _blocked_out, _cat_out = _safety_check_output(reply)
                        if _blocked_out:
                            _safety_log_block(_cat_out, "output")
                            return _SAFETY_REFUSAL
                        # 存上下文: 本轮用户 + 助手回复
                        if history_key and reply:
                            history.append({"role": "user", "content": text})
                            history.append({"role": "assistant", "content": reply})
                            _save_history(history_key, history)
                        return reply
                except Exception as e:
                    log.warning(f"实时兜底失败: {e}")
            reply = (msg.get("content") or "").strip()
        else:
            # 执行工具，把结果喂回模型，让它组织最终答案
            # 只执行最多 3 个工具调用，避免模型循环调用
            messages.append({"role": "assistant", "content": msg.get("content") or "", "tool_calls": tool_calls})
            for call in tool_calls[:3]:
                try:
                    fname = call["function"]["name"]
                    args = json.loads(call["function"].get("arguments") or "{}")
                    result = _run_tool(fname, args, history_key=history_key)
                except Exception as e:
                    result = f"工具调用失败：{e}"
                messages.append({
                    "role": "tool", "tool_call_id": call.get("id", ""),
                    "content": result or "没有查到结果",
                })
            body2 = _call_deepseek(api_key, messages, None, 2000 if (is_code or is_long) else 500)
            if not body2:
                return None
            reply = (body2["choices"][0]["message"].get("content") or "").strip()
            # 工具结果里如果明确说了“没有查到”，不要让模型再编一个大概糊弄过去
            if not reply:
                reply = "这次没查到，你再问一次试试～"
        # 内容安全（输出层）：命中不回原文、不记历史
        _blocked_out, _cat_out = _safety_check_output(reply or "")
        if _blocked_out:
            _safety_log_block(_cat_out, "output")
            return _SAFETY_REFUSAL
        # 存上下文: 本轮用户 + 助手回复
        if history_key and reply:
            history.append({"role": "user", "content": text})
            history.append({"role": "assistant", "content": reply})
            _save_history(history_key, history)
        return reply
    except Exception as e:
        log.warning(f"AI 调用失败, 回退本地回复: {e}")
        return None


def _http_get(url: str, timeout: int = 15) -> bytes | None:
    """用 curl 拉外部接口。urllib 走代理时经常 IncompleteRead / 超时，
    curl 稳得多，失败就重试 3 次。返回原始字节，失败返回 None。"""
    import subprocess as _sp

    for attempt in range(3):
        try:
            r = _sp.run(
                ["curl", "-s", "--max-time", str(timeout), "-A", "Mozilla/5.0", url],
                capture_output=True, timeout=timeout + 5,
            )
            if r.returncode == 0 and r.stdout:
                return r.stdout
            log.warning(f"curl 第 {attempt + 1} 次失败: rc={r.returncode} url={url[:80]}")
        except Exception as e:
            log.warning(f"curl 第 {attempt + 1} 次异常: {e}")
        if attempt < 2:
            time.sleep(1)
    return None


def _http_post_json(url: str, payload: dict, headers: dict, timeout: int = 60) -> bytes | None:
    """用 curl POST JSON。DeepSeek API 走 urllib 时偶尔也会 IncompleteRead，
    改走 curl 更稳，失败重试 2 次。"""
    import subprocess as _sp

    body = json.dumps(payload)
    for attempt in range(2):
        try:
            cmd = ["curl", "-s", "--max-time", str(timeout), "-X", "POST", url]
            for k, v in headers.items():
                cmd += ["-H", f"{k}: {v}"]
            cmd += ["-d", body]
            r = _sp.run(cmd, capture_output=True, timeout=timeout + 5)
            if r.returncode == 0 and r.stdout:
                return r.stdout
            log.warning(f"curl POST 第 {attempt + 1} 次失败: rc={r.returncode}")
        except Exception as e:
            log.warning(f"curl POST 第 {attempt + 1} 次异常: {e}")
        if attempt < 1:
            time.sleep(1)
    return None


# ---- 工具结果缓存：天气 10 分钟、股价 2 分钟、新闻 30 分钟 ----
# 成熟做法：同样的查询短时间内不重复调接口，既省钱又避开限流。
# 缓存只在内存里，机器人重启就清空，不会把旧数据当成新的。
_CACHE: dict = {}


def _cache_get(key: str, ttl: int):
    try:
        val, ts = _CACHE.get(key, (None, 0))
        if val is not None and int(time.time()) - ts < ttl:
            return val
    except Exception:
        pass
    return None


def _cache_set(key: str, val):
    try:
        _CACHE[key] = (val, int(time.time()))
        if len(_CACHE) > 100:
            _CACHE.clear()
    except Exception:
        pass


def _call_deepseek(api_key: str, messages: list, tools: list | None, max_tokens: int) -> dict | None:
    """调一次 DeepSeek chat completions，走 curl（比 urllib 稳）。
    tools 为 None 时不带 tools 参数。返回解析后的 JSON，失败返回 None。"""
    payload = {
        "model": "deepseek-chat",
        "messages": messages,
        "temperature": 0.7,
        "max_tokens": max_tokens,
    }
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"
    raw = _http_post_json(
        "https://api.deepseek.com/chat/completions",
        payload,
        {"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        timeout=60,
    )
    if not raw:
        return None
    try:
        return json.loads(raw.decode())
    except Exception as e:
        log.warning(f"DeepSeek 返回解析失败: {e}")
        return None


def _run_tool_inner(name: str, args: dict, history_key: str = "") -> str:
    """执行一个工具调用，返回给模型的文本结果。"""
    if name == "get_weather":
        cities = args.get("cities") or []
        if isinstance(cities, str):
            cities = [cities]
        results = []
        for c in cities[:3]:
            w = _get_weather(str(c))
            if w:
                results.append(w)
        return "\n".join(results) if results else "没有查到天气"
    if name == "get_stock_price":
        out = _get_stock_price(str(args.get("query", "")))
        if out:
            return out
        # 股价接口都失败时，降级用通用搜索找股价新闻，不要直接说查不到
        out2 = _search_web(str(args.get("query", "")) + " 股价")
        return out2 or "没有查到股价"
    if name == "search_news":
        out = _search_news(str(args.get("query", "") or ""), history_key=history_key)
        if out:
            return out
        # 新闻接口都失败时，降级用通用搜索
        out2 = _search_web(str(args.get("query", "") or "今日时事"))
        return out2 or "没有查到新闻"
    if name == "fetch_article":
        # 用户说“第一条/第五条/看详情”时，按上次新闻列表的序号抓正文
        try:
            idx = int(args.get("index", 0))
        except Exception:
            idx = 0
        items = _load_last_news(history_key)
        if not items or idx < 1 or idx > len(items):
            return "没有找到这条新闻，先问一次今日时事，我再给你展开。"
        item = items[idx - 1]
        title = item.get("title", "")
        link = item.get("link", "")
        # 1) 先试直接抓原文正文
        if link:
            body = _fetch_article(link)
            if body:
                return f"标题：{title}\n来源：{item.get('source','')}\n正文：\n{body}"
        # 2) 抓不到正文（Google 跳转链接 curl 跟不过去、原文反爬/要 JS），
        #    降级按标题再搜一轮，用多家报道的摘要拼出详情，不要只说“正文没抓到”
        #    标题里常带“ - 来源”后缀，先去掉再搜
        kw = title.split(" - ")[0].strip()
        if len(kw) > 30:
            kw = kw[:30]
        extra = _search_web(kw) if kw else None
        if extra:
            # 直接给多家报道的摘要当详情，不要先道歉说正文没抓到
            return f"标题：{title}\n来源：{item.get('source','')}\n多家报道摘要：\n{extra}"
        return f"标题：{title}\n来源：{item.get('source','')}\n详情暂时只有标题和来源，正文和更多报道都没抓到。"
    if name == "search_web":
        out = _search_web(str(args.get("query", "")))
        return out or "没有搜到相关内容"
    if name == "get_current_time":
        try:
            import datetime as _dt
            _now = _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=8)))
            _week = "一二三四五六日"[_now.weekday()]
            return f"现在北京时间 {_now.strftime('%Y年%m月%d日 %H:%M')}，星期{_week}"
        except Exception:
            return "时间获取失败"
    return f"未知工具：{name}"


# ---- 工具隔离/加固（轻量升级 2026-12-01）----
# 白名单 + 参数清洗 + 超时保护：模型传什么都先过这一层，失败返回明确文本不抛异常。
_TOOL_ALLOWLIST = {"get_weather", "get_stock_price", "search_news", "search_web", "get_current_time", "fetch_article"}
_TOOL_EXECUTOR = None  # 懒加载 ThreadPoolExecutor，工具在后台线程跑，主线程只等 90 秒


def _clean_tool_args(name: str, args: dict) -> dict:
    """工具参数清洗：只留白名单工具认识的字段，字符串截断 200 字。"""
    if not isinstance(args, dict):
        return {}
    out: dict = {}

    def _s(v) -> str:
        return str(v)[:200] if v is not None else ""

    if name == "get_weather":
        cities = args.get("cities") or []
        if isinstance(cities, str):
            cities = [cities]
        out["cities"] = [_s(c) for c in list(cities)[:3] if str(c).strip()]
    elif name in ("get_stock_price", "search_news", "search_web"):
        out["query"] = _s(args.get("query", ""))
    elif name == "fetch_article":
        try:
            out["index"] = max(1, min(5, int(args.get("index", 0))))
        except Exception:
            out["index"] = 0
    return out


def _run_tool(name: str, args: dict, history_key: str = "") -> str:
    """工具调用入口：白名单 + 参数清洗 + 90 秒超时保护。"""
    global _TOOL_EXECUTOR
    if name not in _TOOL_ALLOWLIST:
        return f"未知工具：{name}"
    clean = _clean_tool_args(name, args)
    try:
        import concurrent.futures as _cf

        if _TOOL_EXECUTOR is None:
            _TOOL_EXECUTOR = _cf.ThreadPoolExecutor(max_workers=2, thread_name_prefix="tool")
        fut = _TOOL_EXECUTOR.submit(_run_tool_inner, name, clean, history_key)
        return fut.result(timeout=90) or "没有查到结果"
    except _cf.TimeoutError:
        log.warning(f"工具 {name} 调用超时（90 秒）")
        return "工具调用超时了，稍后再试一次吧"
    except Exception as e:
        log.warning(f"工具 {name} 执行失败: {e}")
        return f"工具调用失败：{e}"


# 省份 / 直辖市 -> 省会（查天气时用省会，wttr.in 对省份名经常定位错地方）
_CITY_ALIAS = {
    "海南": "海口", "广东": "广州", "四川": "成都", "西藏": "拉萨",
    "新疆": "乌鲁木齐", "云南": "昆明", "贵州": "贵阳", "广西": "南宁",
    "湖南": "长沙", "湖北": "武汉", "河南": "郑州", "河北": "石家庄",
    "山西": "太原", "陕西": "西安", "甘肃": "兰州", "青海": "西宁",
    "宁夏": "银川", "内蒙古": "呼和浩特", "辽宁": "沈阳", "吉林": "长春",
    "黑龙江": "哈尔滨", "江苏": "南京", "浙江": "杭州", "安徽": "合肥",
    "福建": "福州", "江西": "南昌", "山东": "济南", "台湾": "台北",
    "香港": "香港", "澳门": "澳门",
    "纽约": "New York", "旧金山": "San Francisco", "华盛顿": "Washington",
    "洛杉矶": "Los Angeles", "芝加哥": "Chicago", "波士顿": "Boston",
}


def _clean_city(raw: str) -> str:
    """把“今日纽约天气”这类话里的修饰词去掉，只留城市名。"""
    s = raw.strip()
    for w in ("今日", "今天", "现在", "目前", "实时", "详细", "天气", "怎么样",
              "如何", "查询", "查一下", "帮我查", "请问", "的", "一下"):
        s = s.replace(w, "")
    s = s.strip(" ，,、？?！!。")
    return _CITY_ALIAS.get(s, s)


def _parse_cities(text: str) -> list:
    """从“今日纽约天气 旧金山天气 华盛顿天气”里拆出多个城市。
    按“天气”切分，每段清理后得到一个城市，最多 3 个。"""
    import re as _re
    parts = _re.split(r"天气", text)
    cities = []
    for p in parts:
        c = _clean_city(p)
        if c and c not in cities:
            cities.append(c)
        if len(cities) >= 3:
            break
    return cities


def _get_weather(city: str) -> str | None:
    """查实时天气，用 wttr.in（免 Key），返回中文一句话，没查到返回 None。
    DeepSeek 本身没有联网能力，查不到实时天气、新闻、股价，
    这类问题要先调外部 API 拿到数据，再回给用户。"""
    if not city:
        return None
    import urllib.parse as _parse

    city = _clean_city(city)
    cached = _cache_get(f"weather:{city}", 600)
    if cached:
        return cached
    # 别名城市（纽约/华盛顿等）显示用中文原名，wttr.in 经常返回 Greenwich Village / Southwest 这种街区名
    display = city
    for cn, en in _CITY_ALIAS.items():
        if en == city:
            display = cn
            break
    raw = _http_get(f"https://wttr.in/{_parse.quote(city)}?format=j1&lang=zh")
    if raw:
        try:
            out = _format_wttr_weather(display, json.loads(raw.decode()))
            if out:
                _cache_set(f"weather:{city}", out)
                return out
        except Exception as e:
            log.warning(f"解析天气失败: {e}")
    # 兜底：Open-Meteo
    try:
        out = _get_weather_openmeteo(city)
        if out:
            _cache_set(f"weather:{city}", out)
        return out
    except Exception as e:
        log.warning(f"查天气 Open-Meteo 也失败: {e}")
        return None


def _format_wttr_weather(city: str, data: dict) -> str:
    try:
        cur = data["current_condition"][0]
        # city 已经是显示用的中文名（别名城市传中文原名），直接用它，不用 wttr 返回的街区名
        name = city
        desc_en = cur.get("weatherDesc", [{}])[0].get("value", "")
        desc_map = {
            "clear": "晴", "sunny": "晴", "partly cloudy": "多云",
            "cloudy": "阴", "overcast": "阴", "mist": "薄雾",
            "fog": "雾", "light rain": "小雨", "moderate rain": "中雨",
            "heavy rain": "大雨", "light snow": "小雪", "moderate snow": "中雪",
            "heavy snow": "大雪", "thundery outbreaks possible": "可能有雷阵雨",
            "patchy rain possible": "可能有阵雨", "patchy light rain": "零星小雨",
            "patchy rain nearby": "附近有阵雨", "light drizzle": "毛毛雨",
            "patchy light drizzle": "零星毛毛雨",
        }
        desc = desc_map.get(desc_en.strip().lower(), desc_en)
        return (
            f"{name} 当前 {cur.get('temp_C')}°C，{desc}，"
            f"体感 {cur.get('FeelsLikeC')}°C，湿度 {cur.get('humidity')}%，"
            f"风速 {cur.get('windspeedKmph')} km/h，降水 {cur.get('precipMM')} mm"
        )
    except Exception as e:
        log.warning(f"解析天气失败: {e}")
        return None


def _get_weather_openmeteo(city: str) -> str | None:
    """Open-Meteo 兜底：先地理编码，再查预报。"""
    import urllib.parse as _parse

    raw = _http_get(
        f"https://geocoding-api.open-meteo.com/v1/search?name={_parse.quote(city)}&count=1&language=zh&format=json"
    )
    if not raw:
        return None
    geo = json.loads(raw.decode())
    if not geo.get("results"):
        return None
    loc = geo["results"][0]
    lat, lon = loc["latitude"], loc["longitude"]
    name = loc.get("name", city)
    raw2 = _http_get(
        f"https://api.open-meteo.com/v1/forecast?latitude={lat}&longitude={lon}"
        f"&current=temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m&timezone=auto"
    )
    if not raw2:
        return None
    w = json.loads(raw2.decode())
    cur = w.get("current", {})
    code_map = {0: "晴", 1: "多云", 2: "多云", 3: "阴", 45: "雾", 48: "雾",
                51: "毛毛雨", 53: "毛毛雨", 55: "毛毛雨", 61: "小雨", 63: "中雨",
                65: "大雨", 71: "小雪", 73: "中雪", 75: "大雪", 95: "雷阵雨"}
    desc = code_map.get(cur.get("weather_code"), "")
    return (
        f"{name} 当前 {cur.get('temperature_2m')}°C，{desc}，"
        f"湿度 {cur.get('relative_humidity_2m')}%，风速 {cur.get('wind_speed_10m')} km/h"
    )


# 上次新闻列表（标题+链接），供“第X条/看详情”时抓正文用。
# RSS 只给标题不给正文，要看详情必须按链接去原文抓，这是另外一步。
# 存到文件里，机器人重启也不丢。
_LAST_NEWS: dict = {}


def _save_last_news(history_key: str, items: list):
    try:
        _LAST_NEWS[history_key] = items
        d = BASE_DIR / "last_news"
        d.mkdir(parents=True, exist_ok=True)
        safe = "".join(c if c.isalnum() else "_" for c in history_key)
        with open(d / (safe + ".json"), "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False)
        _prune_dir(d)
    except Exception:
        pass


def _load_last_news(history_key: str) -> list:
    try:
        if history_key in _LAST_NEWS:
            return _LAST_NEWS[history_key]
        safe = "".join(c if c.isalnum() else "_" for c in history_key)
        p = BASE_DIR / "last_news" / (safe + ".json")
        with open(p, encoding="utf-8") as f:
            items = json.load(f)
        _LAST_NEWS[history_key] = items
        return items
    except Exception:
        return []


def _fetch_article(url: str) -> str | None:
    """抓新闻正文：Trafilatura 优先，<p> 正则回退（见 article.py）。
    Jina Reader 对新华网等中文站匿名访问会 403，不用；直接抓原文最稳。
    有的站是 JS 渲染或反爬，抓不到就返回 None，不要反复重试。"""
    return _article_mod.fetch_article_text(url)


def _normalize_news_query(query: str) -> str:
    """把“今天大事 / 今日头条 / 今日时事 / 时事”这类泛问归一成空（= 今日头条），
    只有带了具体关键词（如 APEC、AI、美股）才当关键词搜。
    否则按“今天大事”去搜，Google/Bing 都会返回一堆含“大事”二字的随机文章。"""
    q = (query or "").strip()
    if not q:
        return ""
    for w in ("今天", "今日", "的", "一下"):
        q = q.replace(w, "")
    q = q.strip(" ，,、？?！!。")
    if q in ("大事", "大事件", "头条", "时事", "热点", "要闻", "新闻", "大事记"):
        return ""
    return q


def _search_news(query: str = "", history_key: str = "") -> str | None:
    """查今天时事 / 搜新闻：Google News RSS 为主，Bing News RSS 兜底（免 Key）。
    query 为空返回今日头条 Top 5，有关键词就按关键词搜，返回 Top 3。
    DeepSeek 没有联网能力，只能靠外部接口拿实时新闻。
    30 分钟缓存：同样的查询不重复调接口，既省调用又避开限流。
    注意：Google News 经代理偶尔返回截断的残缺 XML，解析失败就换下一个源，不要缓存失败结果。
    缓存里同时存条目列表，命中缓存时也要恢复 _LAST_NEWS，否则“第X条”在缓存期内找不到上次列表。"""
    query = _normalize_news_query(query)
    cache_key = f"news:{query}"
    cached = _cache_get(cache_key, 1800)
    if cached:
        # cached 可能是旧格式字符串，也可能是新格式 dict
        if isinstance(cached, dict):
            if history_key and cached.get("items"):
                _save_last_news(history_key, cached["items"])
            return cached.get("text")
        return cached
    try:
        import urllib.parse as _parse
        import xml.etree.ElementTree as _ET

        if query:
            limit = 3
            head = f"关于“{query}”的最新消息："
            urls = [
                "https://news.google.com/rss/search?q=" + _parse.quote(query) + "&hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
                "https://www.bing.com/news/search?q=" + _parse.quote(query) + "&format=rss",
            ]
        else:
            limit = 5
            head = "今天时事 Top 5："
            # 今日头条的 Bing 兜底不要按“今日时事”搜关键词（会返回极狐汽车这类随机文章），
            # 改按“中国”搜，至少是当天正经新闻；Google News 为主，通常能直接返回。
            urls = [
                "https://news.google.com/rss?hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
                "https://news.google.com/rss?hl=zh-CN&gl=CN&ceid=CN:zh-Hans",
                "https://www.bing.com/news/search?q=%E4%B8%AD%E5%9B%BD&format=rss",
            ]
        for url in urls:
            try:
                raw = _http_get(url)
                if not raw:
                    continue
                root = _ET.fromstring(raw)
                items = root.findall(".//item")[:limit]
                if not items:
                    continue
                lines = [head]
                saved = []
                for i, it in enumerate(items, 1):
                    title = (it.findtext("title") or "").strip()
                    link = (it.findtext("link") or "").strip()
                    src = ""
                    src_el = it.find("source")
                    if src_el is not None and src_el.text:
                        src = src_el.text.strip()
                    saved.append({"title": title, "link": link, "source": src})
                    if len(title) > 60:
                        title = title[:60] + "…"
                    lines.append(f"{i}. {title}")
                out = "\n".join(lines)
                _cache_set(cache_key, {"text": out, "items": saved})
                if history_key:
                    _save_last_news(history_key, saved)
                return out
            except Exception as e:
                log.warning(f"查新闻 {url[:40]} 失败: {e}")
                continue
        return None
    except Exception as e:
        log.warning(f"查新闻失败: {e}")
        return None


def _get_stock_price(query: str) -> str | None:
    """查实时股价：用 Yahoo Finance（免 Key）。
    支持中文名（英伟达、苹果、特斯拉等）和直接代码（NVDA、AAPL）。"""
    ticker_map = {
        "英伟达": "NVDA", "nvda": "NVDA", "黄仁勋": "NVDA",
        "苹果": "AAPL", "aapl": "AAPL",
        "特斯拉": "TSLA", "tsla": "TSLA",
        "微软": "MSFT", "msft": "MSFT",
        "谷歌": "GOOGL", "googl": "GOOGL", "google": "GOOGL",
        "亚马逊": "AMZN", "amzn": "AMZN",
        "meta": "META", "脸书": "META", "facebook": "META",
        "台积电": "TSM", "tsm": "TSM",
        "amd": "AMD", "超微": "AMD",
        "英特尔": "INTC", "intc": "INTC",
        "比特币": "BTC-USD", "btc": "BTC-USD",
        "以太坊": "ETH-USD", "eth": "ETH-USD",
        "黄金": "GC=F", "原油": "CL=F",
    }
    ticker = None
    q = query.lower()
    for name, sym in ticker_map.items():
        if name.lower() in q:
            ticker = sym
            break
    if not ticker:
        # 直接是代码，如 NVDA、AAPL
        import re as _re
        m = _re.search(r"\b[A-Z]{1,5}\b", query.upper())
        if m:
            ticker = m.group(0)
    if not ticker:
        return None
    cached = _cache_get(f"stock:{ticker}", 120)
    if cached:
        return cached
    # 1) Yahoo Finance 为主
    out = _get_stock_yahoo(ticker)
    if out:
        _cache_set(f"stock:{ticker}", out)
        return out
    # 2) 腾讯行情兜底（美股，免 Key，实测走代理很稳）
    out = _get_stock_tencent(ticker)
    if out:
        _cache_set(f"stock:{ticker}", out)
        return out
    return None


def _get_stock_yahoo(ticker: str) -> str | None:
    """Yahoo Finance 查股价。range=1d 才能拿到正确的昨日收盘价，
    range=5d 的 chartPreviousClose 是 5 天前的，会算错涨跌。"""
    try:
        import datetime as _dt

        raw = _http_get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1d"
        )
        if not raw:
            return None
        data = json.loads(raw.decode())
        meta = data["chart"]["result"][0]["meta"]
        price = meta.get("regularMarketPrice")
        prev = meta.get("previousClose") or meta.get("chartPreviousClose")
        pct = meta.get("regularMarketChangePercent")
        ts = meta.get("regularMarketTime")
        if price is None:
            return None
        tstr = ""
        if ts:
            tstr = _dt.datetime.fromtimestamp(ts, tz=_dt.timezone(_dt.timedelta(hours=8))).strftime("%m-%d %H:%M")
        change = ""
        if prev and price:
            diff = price - prev
            sign = "+" if diff >= 0 else ""
            change = f"，较昨日 {sign}{diff:.2f}（{pct:+.2f}%）" if pct is not None else f"，较昨日 {sign}{diff:.2f}"
        return f"{ticker} 当前 ${price:.2f}{change}（美东时间 {tstr}，北京时间）"
    except Exception as e:
        log.warning(f"Yahoo 查股价失败: {e}")
        return None


def _get_stock_tencent(ticker: str) -> str | None:
    """腾讯行情兜底：qt.gtimg.cn/q=usNVDA，免 Key。
    返回格式 v_usNVDA="200~英伟达~NVDA.OQ~155.46~156.14~...~2026-11-17 16:00:01~-0.68~-0.44~..."
    只支持美股代码（NVDA/AAPL/TSLA 等），不含 - 的代码才走这里。"""
    try:
        if "-" in ticker or "=" in ticker:
            return None
        raw = _http_get(f"http://qt.gtimg.cn/q=us{ticker}")
        if not raw:
            return None
        text = raw.decode("gbk", errors="ignore")
        # v_usNVDA="200~...~155.46~156.14~..."
        import re as _re
        m = _re.search(r'"([^"]+)"', text)
        if not m:
            return None
        parts = m.group(1).split("~")
        if len(parts) < 5 or parts[0] != "200":
            return None
        price = float(parts[3])
        prev = float(parts[4])
        diff = price - prev
        pct = diff / prev * 100 if prev else 0
        sign = "+" if diff >= 0 else ""
        return f"{ticker} 当前 ${price:.2f}，较昨日 {sign}{diff:.2f}（{pct:+.2f}%）"
    except Exception as e:
        log.warning(f"腾讯查股价失败: {e}")
        return None


def _search_tavily(query: str) -> str | None:
    """Tavily 搜索（AI 智能体首选，返回 LLM 友好的摘要结果）。
    免费版每月 1000 次，不用就不用，不花钱。Key 放 .env 的 TAVILY_API_KEY，
    没配就返回 None，自动走免费兜底。"""
    api_key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not api_key:
        return None
    raw = _http_post_json(
        "https://api.tavily.com/search",
        {"api_key": api_key, "query": query, "max_results": 3,
         "search_depth": "basic", "include_answer": False},
        {"Content-Type": "application/json"},
        timeout=20,
    )
    if not raw:
        return None
    try:
        data = json.loads(raw.decode())
        results = data.get("results") or []
        if not results:
            return None
        lines = [f"关于“{query}”的搜索结果："]
        for r in results[:3]:
            title = (r.get("title") or "").strip()
            content = (r.get("content") or "").strip()
            if len(content) > 120:
                content = content[:120] + "…"
            lines.append(f"- {title}：{content}")
        return "\n".join(lines)
    except Exception as e:
        log.warning(f"Tavily 搜索失败: {e}")
        return None


def _search_serper(query: str) -> str | None:
    """Serper 搜索（Google SERP，最便宜的 Google 结果接口）。
    注册送 2500 次免费查询。Key 放 .env 的 SERPER_API_KEY，没配返回 None。"""
    api_key = os.environ.get("SERPER_API_KEY", "").strip()
    if not api_key:
        return None
    raw = _http_post_json(
        "https://google.serper.dev/search",
        {"q": query, "num": 3, "hl": "zh-cn"},
        {"Content-Type": "application/json", "X-API-KEY": api_key},
        timeout=20,
    )
    if not raw:
        return None
    try:
        data = json.loads(raw.decode())
        results = data.get("organic") or []
        if not results:
            return None
        lines = [f"关于“{query}”的搜索结果："]
        for r in results[:3]:
            title = (r.get("title") or "").strip()
            snippet = (r.get("snippet") or "").strip()
            if len(snippet) > 120:
                snippet = snippet[:120] + "…"
            lines.append(f"- {title}：{snippet}")
        return "\n".join(lines)
    except Exception as e:
        log.warning(f"Serper 搜索失败: {e}")
        return None


def _search_web(query: str) -> str | None:
    """通用联网搜索，按这个顺序级联，哪个有结果用哪个：
    1) Tavily（免费版 1000 次/月，需 Key，AI 友好度最高）
    2) Serper（注册送 2500 次，需 Key，Google 原生结果）
    3) Google News RSS（免 Key，实时新闻、议程类最准）
    4) 维基百科（免 Key，背景、定义类）
    返回带来源的 Top 3，供模型组织答案，不要直接把原始标题丢给用户。"""
    cached = _cache_get(f"web:{query}", 1800)
    if cached:
        return cached
    # 1) Tavily（有 Key 才走，没 Key 直接跳过）
    result = _search_tavily(query)
    if result:
        _cache_set(f"web:{query}", result)
        return result
    # 2) Serper（有 Key 才走）
    result = _search_serper(query)
    if result:
        _cache_set(f"web:{query}", result)
        return result
    # 3) Google News RSS 按关键词搜
    result = _search_news(query)
    if result:
        _cache_set(f"web:{query}", result)
        return result
    # 2) 维基百科
    try:
        import urllib.parse as _parse
        raw = _http_get(
            "https://zh.wikipedia.org/w/api.php?action=query&list=search&srsearch="
            + _parse.quote(query) + "&format=json&srlimit=3"
        )
        if raw:
            data = json.loads(raw.decode())
            items = data.get("query", {}).get("search", [])
            if items:
                lines = [f"关于“{query}”的资料："]
                for it in items:
                    title = it.get("title", "")
                    snippet = (it.get("snippet", "") or "").replace("<span class=\"searchmatch\">", "").replace("</span>", "")
                    import re as _re
                    snippet = _re.sub(r"<[^>]+>", "", snippet)
                    lines.append(f"- {title}：{snippet[:80]}")
                out = "\n".join(lines)
                _cache_set(f"web:{query}", out)
                return out
    except Exception as e:
        log.warning(f"查维基失败: {e}")
    return None


def _split_message(text: str, max_len: int = 300) -> list:
    """长回复按 300 字一段切开，尽量在句号 / 换行处断开。
    QQ 单条被动消息太长会被截断，5 分钟内同一条原消息最多回 5 次，
    所以长文要分 2-5 条发，每条用不同的 msg_seq。"""
    if len(text) <= max_len:
        return [text]
    chunks = []
    rest = text
    while rest:
        if len(rest) <= max_len:
            chunks.append(rest)
            break
        # 在前 max_len 字里找最后一个换行或句号，尽量不断句
        cut = max_len
        for sep in ("\n\n", "\n", "。", "！", "？", "；"):
            pos = rest.rfind(sep, 0, max_len)
            if pos > max_len // 2:
                cut = pos + len(sep)
                break
        chunks.append(rest[:cut].strip())
        rest = rest[cut:].strip()
        if len(chunks) >= 5:
            # 超过 5 条就截断，提示用户让机器人继续
            chunks[-1] += "\n（太长了，剩下的说“继续”我再发）"
            break
    return [c for c in chunks if c]


def handle_command(text: str, sender_name: str = "", history_key: str = "",
                   group_openid: str = "", member_openid: str = "") -> str:
    """核心回复逻辑: 在这里加你的功能。返回要回复的文字。"""
    t = clean_text(text).strip()

    if not t:
        return "你好, 我在。发 /help 看我会什么。"

    # 内容安全（输入层，轻量升级 2026-12-01）：命中直接拒绝，不走 DeepSeek，不记历史
    _blocked_in, _cat_in = _safety_check_input(t)
    if _blocked_in:
        _safety_log_block(_cat_in, "input")
        return _SAFETY_REFUSAL

    low = t.lower()

    # 回复耗时统计（2026-12-01）：在 _ask_ai 之前拦截，不走 DeepSeek，
    # 不记历史（避免“问耗时”本身被当成上一条话题循环）。
    # 显式命令：/耗时 / 耗时统计，返回本群/本聊的统计。
    if t in ("/耗时", "耗时统计", "耗时", "/latency"):
        return _latency_mod.format_stats(history_key)
    _latency_q = (
        "回复花了多久", "回覆花了多久", "你回复用了多久", "回复用了多久",
        "花了多久", "耗时多久", "延迟多少", "你花了多久",
        "刚才花了多久", "上一条花了多久",
    )
    if any(k in t for k in _latency_q) or "耗时" in t:
        return _latency_mod.format_last(history_key)

    # 打错的 /help 也认
    if t in ("/help", "帮助", "help", "/hlep", "/halp", "/hep"):
        return (
            "我会这些:\n"
            "/ping - 测试我是不是活着\n"
            "/help - 看这个帮助\n"
            "你好 - 打个招呼\n"
            "复读 xxx - 我把 xxx 再说一遍\n"
            "签到 - 每天打卡记分（群里 @我 发）\n"
            "积分 - 查自己的总积分和连续天数\n"
            "排行榜 - 看本群积分前 10 名\n"
            "/耗时 - 看本群回复耗时统计\n"
            "问“回复花了多久” - 看上一条花了多久\n"
            "直接 @我 说话 - 我会回你"
        )

    if t in ("/ping", "ping"):
        return "pong! 我在线。"

    # 群签到记分：本地秒回，不走 DeepSeek（checkin.py，SQLite 存）。
    # 必须在 _ask_ai 之前拦截，否则“签到”会被当成闲聊回给模型。
    _checkin_reply = checkin.route(t, group_openid, member_openid, sender_name)
    if _checkin_reply is not None:
        return _checkin_reply

    # 身份问题: 你是什么模型 / 你是谁 / 你是什么
    if any(k in t for k in ("你是什么模型", "你是谁", "你是什么", "你叫什么", "介绍一下你")):
        return f"我是 {BOT_NAME}，一个 QQ 机器人，就在你们群里。平时能回消息、复读、打招呼，聊天还在升级中，有问题直接 @我。"

    # 打招呼: 你好 / 大家好 / 来给大家打个招呼
    if any(k in t for k in ("打个招呼", "给大家打个招呼", "打招呼")):
        return f"大家好！我是 {BOT_NAME}，很高兴认识大家！有事直接 @我，发 /help 看我会什么。"
    if t in ("你好", "hello", "hi", "你好呀", "你好啊", "大家好", "嗨"):
        name = f" {sender_name}" if sender_name else ""
        return f"你好{name}！我是 {BOT_NAME}，发 /help 看看我会什么。"

    if t in ("谢谢", "谢谢你", "感谢"):
        return "不客气, 有事再 @我。"
    if t in ("再见", "拜拜", "晚安"):
        return "拜拜, 下次见!"

    if t.startswith("复读 "):
        return t[3:].strip() or "你要我复读什么?"
    if t.startswith("复读"):
        return t[2:].strip() or "你要我复读什么?"

    # “第X条”确定性处理：不靠模型猜，直接按上次新闻列表抓详情。
    # 模型对“第三”这种光秃秃的序号经常不调工具，还会自己编“正文没抓到”；
    # 这里先拦截，序号格式包括 第三 / 第三条 / 第3条 / 展开第三 / 看第三条。
    _m = re.match(r"^(?:展开|看|讲讲|说说)?第?([一二三四五12345])(条|个|则)?(?:详情|内容)?$", t)
    if _m and history_key:
        _cn = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}
        _idx = _cn.get(_m.group(1)) or int(_m.group(1))
        _detail = _run_tool("fetch_article", {"index": _idx}, history_key=history_key)
        if _detail and "没有找到这条新闻" not in _detail:
            # 直接返回工具结果（标题+来源+多家报道摘要），不经模型再组织，
            # 避免模型又加一句“正文没抓到，要不要换关键词”。
            if history_key:
                h = _load_history(history_key)
                h.append({"role": "user", "content": t})
                h.append({"role": "assistant", "content": _detail})
                _save_history(history_key, h)
            return _detail
        return "先问一次今日时事，我再给你展开哪条～"

    # “继续搜/搜一下/换”：如果上次刚发过新闻列表，直接把已有列表再给一次，
    # 不要重新调搜索（搜出来的还是同一批标题，还会再说一遍“正文没抓到”）。
    if t in ("继续搜", "搜一下", "换", "再搜", "再搜一下") and history_key:
        _items = _load_last_news(history_key)
        if _items:
            lines = ["刚搜过的时事，再给你一次："]
            for i, it in enumerate(_items, 1):
                lines.append(f"{i}. {(it.get('title') or '')[:60]}")
            lines.append("想看哪条详情，说序号就行～")
            return "\n".join(lines)

    # 实时问题（天气 / 股价 / 时事 / 搜索 / 时间）不再在这里用关键词硬匹配，
    # 全部交给 _ask_ai 里的 Function Calling：模型自己判断要不要调工具，
    # 自己抽参数（多城市、带修饰词的问法都能处理），查不到就明确说查不到，不编大概。
    # 这里只留本地简单指令，剩下的都走大模型 + 工具。
    ai_reply = _ask_ai(t, history_key=history_key)
    if ai_reply:
        return ai_reply

    return f"你说的是「{t}」呀, 我记下了。想聊点具体的可以直接问我, 或者发 /help 看我现在会什么。"


class MyClient(botpy.Client):
    async def on_ready(self):
        log.info(f"机器人已上线, 登录成功, 等待消息... BOT_MODE={BOT_MODE}")

    async def _upload_image_chunked(self, kind: str, target: str, image_path: str) -> str | None:
        """分片直传本地图片到 QQ，返回 file_info。QQ 拉不到外链图片会超时，所以不用 URL 方式。"""
        import hashlib

        data_bytes = Path(image_path).read_bytes()
        file_name = Path(image_path).name
        md5 = hashlib.md5(data_bytes).hexdigest()
        sha1 = hashlib.sha1(data_bytes).hexdigest()
        md5_10m = hashlib.md5(data_bytes[:10002432]).hexdigest()
        is_group = kind == "group"
        if is_group:
            prep = await self.api.post_group_upload_prepare(
                group_openid=target, file_type=1, file_size=str(len(data_bytes)),
                file_name=file_name, md5=md5, sha1=sha1, md5_10m=md5_10m,
            )
        else:
            prep = await self.api.post_c2c_upload_prepare(
                openid=target, file_type=1, file_size=str(len(data_bytes)),
                file_name=file_name, md5=md5, sha1=sha1, md5_10m=md5_10m,
            )
        upload_id = prep.get("upload_id")
        block_size = int(prep.get("block_size") or len(data_bytes))
        parts = prep.get("parts") or []
        log.info(f"[分片上传] upload_id={upload_id} block={block_size} parts={len(parts)}")
        # 逐片 PUT 到 COS 预签名 URL
        async with aiohttp.ClientSession(trust_env=True) as session:
            for part in parts:
                idx = int(part.get("index", 1))
                url = part.get("presigned_url") or part.get("url")
                start = (idx - 1) * block_size
                chunk = data_bytes[start:start + block_size]
                async with session.put(url, data=chunk) as resp:
                    if resp.status not in (200, 201, 204):
                        raise RuntimeError(f"分片 {idx} PUT 失败 {resp.status}")
                part_md5 = hashlib.md5(chunk).hexdigest()
                if is_group:
                    await self.api.post_group_upload_part_finish(
                        group_openid=target, upload_id=upload_id, part_index=idx,
                        block_size=str(len(chunk)), md5=part_md5,
                    )
                else:
                    await self.api.post_c2c_upload_part_finish(
                        openid=target, upload_id=upload_id, part_index=idx,
                        block_size=str(len(chunk)), md5=part_md5,
                    )
        if is_group:
            media = await self.api.post_group_file(
                group_openid=target, file_type=1, upload_id=upload_id,
            )
        else:
            media = await self.api.post_c2c_file(
                openid=target, file_type=1, upload_id=upload_id,
            )
        file_info = media.get("file_info") if isinstance(media, dict) else None
        log.info(f"[分片上传完成] file_info={'有' if file_info else '无'}")
        return file_info

    async def _handle_image_request(self, message, text: str, kind: str) -> bool:
        """可选图片后端（见 docs/image-backend.md）。

        image_backend.py 需提供 generate_image(prompt: str) -> str | None，
        返回本地图片路径。没接后端、生成失败或文件不存在都返回 False，
        调用方回一句“画图没开”，不静默。
        """
        try:
            from image_backend import generate_image
        except Exception:
            return False
        try:
            image_path = generate_image(text)
        except Exception as e:
            log.warning(f"图片后端失败: {e}")
            return False
        if not image_path or not Path(image_path).is_file():
            return False
        try:
            if kind == "group":
                file_info = await self._upload_image_chunked("group", message.group_openid, image_path)
                await self.api.post_group_message(
                    group_openid=message.group_openid,
                    msg_type=7,
                    media={"file_info": file_info} if file_info else None,
                    content="来啦~",
                    msg_id=message.id,
                )
            else:
                file_info = await self._upload_image_chunked("c2c", message.author.user_openid, image_path)
                await self.api.post_c2c_message(
                    openid=message.author.user_openid,
                    msg_type=7,
                    media={"file_info": file_info} if file_info else None,
                    content="来啦~",
                    msg_id=message.id,
                )
            return True
        except Exception as e:
            log.warning(f"发图失败: {e}")
            return False

    # ---- 频道 @ 消息 ----
    async def on_at_message_create(self, message: Message):
        log.info(f"[频道@] {message.author.username}: {message.content}")
        reply = handle_command(message.content, message.author.username or "")
        await message.reply(content=reply)

    # ---- 群聊全量消息（需在群设置里开“获取群内全部消息”）----
    # 开了全量后，@机器人的消息也可能只走 GROUP_MESSAGE_CREATE，不再走
    # GROUP_AT_MESSAGE_CREATE，所以这里看到带 <@ 的消息也要当 @消息处理，
    # 否则机器人就不回了。没 @的才只记上下文、不回复。
    # 用 msg_id 去重：同一条消息两个事件都推过来时，只回一次。
    async def on_group_message_create(self, message: GroupMessage):
        try:
            if getattr(message.author, "bot", False):
                return
            text = (message.content or "").strip()
            if not text:
                return
            sender = getattr(message.author, "username", "") or ""
            if sender == BOT_NAME:
                return
            # 带 <@ 的当 @消息处理（@格式是 <@一串十六进制>，不是 <@!数字>）
            if "<@" in text:
                await self._handle_group_at(message)
                return
            _record_group_context(message.group_openid, sender, text)
        except Exception as e:
            log.warning(f"记录群上下文失败: {e}")

    # ---- 群聊 @ 消息 ----
    async def on_group_at_message_create(self, message: GroupMessage):
        await self._handle_group_at(message)

    async def _handle_group_at(self, message: GroupMessage):
        # 去重：全量 + @ 两个事件可能推同一条消息
        msg_id = getattr(message, "id", "")
        if msg_id:
            if msg_id in _seen_msg_ids:
                return
            _seen_msg_ids.add(msg_id)
            if len(_seen_msg_ids) > 200:
                _seen_msg_ids.clear()
        text = clean_text(message.content)
        log.info(f"[群@] group={message.group_openid}: {message.content}")
        # 回复耗时统计：起点是用户发消息的时间（message.timestamp），
        # 解析失败回退到收到消息时的时间；终点是下面真正发出去之后。
        _start = _latency_mod.message_start_time(message)
        _hkey = f"group_{message.group_openid}"
        _sender = getattr(message.author, "username", "") or ""
        _member = getattr(message.author, "member_openid", "") or ""
        # 简单指令本地秒回
        if is_simple_command(text):
            reply = handle_command(message.content, _sender,
                                   group_openid=message.group_openid,
                                   member_openid=_member)
            await self.api.post_group_message(
                group_openid=message.group_openid,
                msg_type=0,
                content=reply,
                msg_id=message.id,
            )
            _record_latency(_hkey, _start, kind="text", text=text)
            return
        # 其他聊天：
        # - deepseek 模式：文字直接调 DeepSeek 秒回；要图请求走可选图片后端
        # - local 模式：直接本地回
        if BOT_MODE == "deepseek" and not is_image_request(text):
            reply = handle_command(message.content, _sender,
                                   history_key=f"group_{message.group_openid}",
                                   group_openid=message.group_openid,
                                   member_openid=_member)
            # 长回复分段发，每段 300 字左右，用 msg_seq 区分（同一条原消息最多回 5 次）
            for i, chunk in enumerate(_split_message(reply)):
                await self.api.post_group_message(
                    group_openid=message.group_openid,
                    msg_type=0,
                    content=chunk,
                    msg_id=message.id,
                    msg_seq=i + 1,
                )
            _record_latency(_hkey, _start, kind="text", text=text)
            return
        if is_image_request(text):
            # 要图：有图片后端就画图发图，没接就明确说没开，不静默、不排队
            if await self._handle_image_request(message, text, kind="group"):
                _record_latency(_hkey, _start, kind="image", text=text)
                return
            await self.api.post_group_message(
                group_openid=message.group_openid,
                msg_type=0,
                content="画图功能现在没开，要接图片后端请看 docs/image-backend.md，接好后 @我发“来张xxx”就能画了～",
                msg_id=message.id,
            )
            _record_latency(_hkey, _start, kind="text", text=text)
            return
        reply = handle_command(message.content, _sender,
                               group_openid=message.group_openid,
                               member_openid=_member)
        await self.api.post_group_message(
            group_openid=message.group_openid,
            msg_type=0,
            content=reply,
            msg_id=message.id,
        )
        _record_latency(_hkey, _start, kind="text", text=text)

    # ---- 单聊私信 ----
    async def on_c2c_message_create(self, message: C2CMessage):
        text = clean_text(message.content)
        log.info(f"[单聊] {message.author.user_openid}: {message.content}")
        _start = _latency_mod.message_start_time(message)
        _hkey = f"c2c_{message.author.user_openid}"
        _sender = getattr(message.author, "username", "") or ""
        _openid = getattr(message.author, "user_openid", "") or ""
        if is_simple_command(text):
            reply = handle_command(message.content, _sender, member_openid=_openid)
            await self.api.post_c2c_message(
                openid=message.author.user_openid,
                msg_type=0,
                content=reply,
                msg_id=message.id,
            )
            _record_latency(_hkey, _start, kind="text", text=text)
            return
        if BOT_MODE == "deepseek" and not is_image_request(text):
            reply = handle_command(message.content, _sender,
                                   history_key=f"c2c_{message.author.user_openid}",
                                   member_openid=_openid)
            for i, chunk in enumerate(_split_message(reply)):
                await self.api.post_c2c_message(
                    openid=message.author.user_openid,
                    msg_type=0,
                    content=chunk,
                    msg_id=message.id,
                    msg_seq=i + 1,
                )
            _record_latency(_hkey, _start, kind="text", text=text)
            return
        if is_image_request(text):
            # 要图：有图片后端就画图发图，没接就明确说没开，不静默、不排队
            if await self._handle_image_request(message, text, kind="c2c"):
                _record_latency(_hkey, _start, kind="image", text=text)
                return
            await self.api.post_c2c_message(
                openid=message.author.user_openid,
                msg_type=0,
                content="画图功能现在没开，要接图片后端请看 docs/image-backend.md，接好后发“来张xxx”就能画了～",
                msg_id=message.id,
            )
            _record_latency(_hkey, _start, kind="text", text=text)
            return
        reply = handle_command(message.content, _sender, member_openid=_openid)
        await self.api.post_c2c_message(
            openid=message.author.user_openid,
            msg_type=0,
            content=reply,
            msg_id=message.id,
        )
        _record_latency(_hkey, _start, kind="text", text=text)


if __name__ == "__main__":
    appid = os.environ.get("QQBOT_APP_ID", "").strip()
    secret = os.environ.get("QQBOT_APP_SECRET", "").strip()

    if not appid or not secret or appid == "你的AppID":
        print("先填 AppID / AppSecret:")
        print("  1. cp .env.example .env")
        print("  2. 用编辑器打开 .env 填入 q.qq.com 后台看到的 AppID 和 AppSecret")
        print("  3. 再运行 python bot.py")
        raise SystemExit(1)

    # 订阅: 群+单聊 + 频道, 三个场景一起监听
    intents = botpy.Intents(public_guild_messages=True, public_messages=True)

    # Python 3.10+ 需要先建 event loop, 否则 client.run() 可能报错
    try:
        asyncio.get_event_loop()
    except RuntimeError:
        asyncio.new_event_loop()

    client = MyClient(intents=intents)
    client.run(appid=appid, secret=secret)
