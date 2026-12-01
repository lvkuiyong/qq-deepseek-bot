"""可选图片后端示例（不会被 bot.py 自动加载）。

用它的方法：复制这个文件为 image_backend.py，按需改里面的实现。
bot.py 检测到 image_backend.py 存在时，要图请求就会走它；
没有 image_backend.py 时，要图请求会明确回复“画图功能现在没开”。

接口约定（不要改函数名和返回值）：
    def generate_image(prompt: str) -> str | None:
        收到用户要图的话（已去掉 @机器人），返回本地图片路径；
        生成失败返回 None，bot.py 会回一句画图失败。

下面是一个能直接用的实现：调 OpenAI 兼容的生图接口
（/v1/images/generations），把返回的图片下到 images/ 里。
不用这个接口的话，把 generate_image 的函数体换成你自己的实现就行。
只用标准库，不用再装依赖。
"""

import json
import os
import time
import urllib.request
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent


def generate_image(prompt: str) -> str | None:
    api_key = os.environ.get("IMAGE_API_KEY", "").strip()
    base_url = os.environ.get("IMAGE_API_BASE_URL", "").strip().rstrip("/")
    model = os.environ.get("IMAGE_MODEL", "gpt-image-1").strip()
    if not api_key or not base_url:
        # 没配图片接口：返回 None，bot.py 会回一句画图失败
        return None
    try:
        payload = json.dumps({
            "model": model,
            "prompt": prompt,
            "size": "1024x1024",
        }).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/v1/images/generations",
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=120) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        item = (data.get("data") or [None])[0] or {}
        url = item.get("url") or ""
        if not url:
            return None
        out_dir = BASE_DIR / "images"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = out_dir / f"gen-{int(time.time())}.png"
        with urllib.request.urlopen(url, timeout=120) as resp:
            out_path.write_bytes(resp.read())
        return str(out_path)
    except Exception:
        return None
