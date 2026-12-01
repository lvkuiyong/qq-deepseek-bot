"""新闻正文抓取（轻量升级 2026-12-01）。

先用 Trafilatura 抽正文，失败再回退到原来的 <p> 正则。
HTML 由调用方用 curl 拿（bot.py 的 _http_get / 这里自带的 curl），
不让 Trafilatura 自己联网，避免它走代理出问题。
只有 trafilatura 一个新增依赖，没装也能回退到正则，不影响启动。
"""

import html as _html
import logging
import re as _re
import subprocess as _sp
import urllib.parse as _parse

log = logging.getLogger("qqbot.article")

try:
    import trafilatura as _trafilatura
except Exception:  # 没装 trafilatura 时直接走正则回退
    _trafilatura = None
    log.warning("trafilatura 未安装，正文抓取只用 <p> 正则回退")


def _allowed_url(url: str) -> bool:
    """只允许 http/https，防 file://、javascript: 这类非正常 URL。"""
    try:
        p = _parse.urlparse(url or "")
        return p.scheme in ("http", "https") and bool(p.netloc)
    except Exception:
        return False


def _extract_regex(page: str) -> str | None:
    """原来的 <p> 正则抽正文，作为回退。"""
    paras = _re.findall(r"<p[^>]*>(.*?)</p>", page, flags=_re.S | _re.I)
    texts = []
    for p in paras:
        t = _re.sub(r"<[^>]+>", "", p)
        t = _html.unescape(t).strip()
        t = _re.sub(r"\s+", " ", t)
        if len(t) >= 20:
            texts.append(t)
    body = "\n".join(texts)
    if len(body) < 100:
        return None
    return body[:2000]


def fetch_article_text(url: str, timeout: int = 20) -> str | None:
    """抓新闻正文：Trafilatura 优先，<p> 正则回退，抓不到返回 None。"""
    if not _allowed_url(url):
        log.warning(f"抓正文拒绝非 http(s) URL: {(url or '')[:80]}")
        return None
    try:
        r = _sp.run(
            ["curl", "-sL", "--max-time", str(timeout), "-A", "Mozilla/5.0", url],
            capture_output=True, timeout=timeout + 5,
        )
        if r.returncode != 0 or not r.stdout:
            return None
        page = r.stdout.decode("utf-8", errors="ignore")
        # 1) Trafilatura：对正文抽取比 <p> 正则准得多
        if _trafilatura is not None:
            try:
                body = _trafilatura.extract(
                    page, include_comments=False, include_tables=False
                )
                if body and len(body.strip()) >= 100:
                    return body.strip()[:2000]
            except Exception as e:
                log.warning(f"Trafilatura 抽正文失败，回退正则: {e}")
        # 2) 回退：原来的 <p> 正则
        return _extract_regex(page)
    except Exception as e:
        log.warning(f"抓正文失败: {e}")
        return None
