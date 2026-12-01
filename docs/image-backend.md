# 图片后端（可选，默认关闭）

文字聊天默认只接 DeepSeek，不画图。用户发“来张猫图”这类要图请求时，
机器人会明确回复画图功能现在没开，不会静默，也不会排队等别人回。

## 怎么开启

1. 复制 `image_backend.example.py` 为 `image_backend.py`（这个文件在 `.gitignore` 里，不会进仓库）。
2. 按里面的说明改实现：调你自己的生图接口，或者换成任何能出图的办法。
3. 重启机器人。要图请求就会走你的后端，图发出去后耗时按图片记。

## 接口约定

`image_backend.py` 只需要提供一个函数，不要改名字和返回值：

```python
def generate_image(prompt: str) -> str | None:
    """收到用户要图的话（已去掉 @机器人），返回本地图片路径；失败返回 None。"""
```

- `prompt` 是用户原话，比如“来张猫图”。
- 返回本地图片的绝对或相对路径，bot.py 会用 QQ 的分片上传接口把图发出去。
- 生成失败返回 `None`，bot.py 会回一句画图失败，不会让群里干等。
- 同步函数就行，不用写 async；里面调 HTTP 接口、调本地模型都可以。

`image_backend.example.py` 里给了一个能直接用的实现：调 OpenAI 兼容的
生图接口（`/v1/images/generations`），配置在 `.env` 里加三行：

```bash
IMAGE_API_KEY="你的图片接口 Key"
IMAGE_API_BASE_URL="https://你的图片接口地址"
IMAGE_MODEL="gpt-image-1"
```

生成的图存在 `images/` 目录下，这个目录也在 `.gitignore` 里。

## 实现建议

- 生图接口超时设长一点（示例里是 120 秒），QQ 这边等图没有硬性时限，
  但群里等太久体验不好，失败就早点返回 `None`。
- 图片建议出 1024x1024 左右的 JPG/PNG，太大 QQ 上传会慢。
- 不要在 `image_backend.py` 里写死 Key，用环境变量或 `.env`。
