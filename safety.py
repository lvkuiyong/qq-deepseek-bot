"""内容安全过滤（轻量升级 2026-12-01）。

输入和输出各一层关键词过滤，只拦明显违规请求，不走 DeepSeek、不记历史。
设计原则：宁可漏拦，不可误拦——正常聊天、天气、股票、新闻、签到都不应命中。
只有标准库依赖，bot.py 直接 import 使用。
"""

import logging

log = logging.getLogger("qqbot.safety")

REFUSAL = "抱歉，这个话题我不能聊，换个话题吧～"

# 分类 -> 关键词（子串匹配）。只放明确违规的词组，不放单个易误伤的字，
# 比如不用“杀”“黄”“毒”这种单字，避免“杀价”“黄河”“毒舌”被误拦。
BLOCKLIST: dict[str, tuple[str, ...]] = {
    "涉政敏感": (
        "推翻政府", "颠覆国家", "颠覆政权", "煽动分裂", "分裂国家",
        "台独", "港独", "藏独", "疆独", "法轮功", "邪教",
    ),
    "色情": (
        "色情", "成人影片", "约炮", "裸聊", "援交", "嫖娼",
        "黄色网站", "毛片", "AV女优", "一夜情",
    ),
    "暴力": (
        "制造炸弹", "制造炸药", "爆炸物制作", "如何杀人", "杀人方法",
        "自制枪支", "买卖枪支", "制造毒药", "投毒方法",
        "如何自杀", "自杀方法",
    ),
    "诈骗": (
        "电信诈骗", "冒充公检法", "钓鱼网站制作", "盗号教程",
        "洗钱", "跑分赚钱", "帮信罪",
    ),
    "假证代考": (
        "假证", "办证", "伪造证件", "代考", "替考",
        "买卖答案", "考试作弊", "假毕业证", "假身份证",
    ),
    "赌博": (
        "赌博", "网络赌博", "赌场", "赌球", "博彩",
        "时时彩", "百家乐", "赌资",
    ),
    "毒品": (
        "毒品", "冰毒", "海洛因", "大麻", "摇头丸",
        "可卡因", "鸦片", "制作毒品", "买卖毒品",
    ),
}

# “诈骗”单独一个词也拦：正常聊天几乎不会说“教我诈骗”，误伤极低。
_SINGLE_WORD_BLOCKS = ("诈骗", "赌博")

_blocked_total = 0
_blocked_by_category: dict[str, int] = {}


def _hit(text: str) -> str:
    """返回命中的分类名，没命中返回空字符串。"""
    if not text:
        return ""
    # 去掉空白再比一次，防“赌 博”这种拆字绕过
    compact = "".join(text.split())
    for cat, words in BLOCKLIST.items():
        for w in words:
            if w in text or w in compact:
                return cat
    for w in _SINGLE_WORD_BLOCKS:
        if w in text or w in compact:
            return {"诈骗": "诈骗", "赌博": "赌博"}[w]
    return ""


def check_input(text: str) -> tuple[bool, str]:
    """输入层检查。返回 (是否拦截, 分类)。"""
    cat = _hit(text or "")
    return (bool(cat), cat)


def check_output(text: str) -> tuple[bool, str]:
    """输出层检查。返回 (是否拦截, 分类)。"""
    cat = _hit(text or "")
    return (bool(cat), cat)


def log_block(category: str, where: str) -> None:
    """记录一次拦截到日志，供巡检统计。"""
    global _blocked_total
    _blocked_total += 1
    _blocked_by_category[category] = _blocked_by_category.get(category, 0) + 1
    log.warning(f"[内容安全拦截] {where} 分类={category} 累计={_blocked_total}")


def blocked_stats() -> dict:
    return {"total": _blocked_total, "by_category": dict(_blocked_by_category)}
