# QQ 机器人：QQ 开放平台 + DeepSeek 直连

QQ 群里的聊天机器人：文字直接调 DeepSeek API 回复，会查实时天气、股价、
今日时事、联网搜索，还带群签到积分、内容安全、新闻正文抓取和耗时统计。
只用免费层就能跑通。

## 特性

- **官方 QQ 路由**：走 QQ 开放平台 WebSocket 模式，不需要域名、不用填回调地址，
  一台能联网的电脑 / 服务器就能跑。
- **DeepSeek 直连**：文字聊天直接调 `deepseek-chat`，约 2–3 秒回，不经过任何中继。
- **工具调用**：DeepSeek Function Calling 自己决定要不要查实时数据——天气、
  股价、今日时事、通用搜索、现在时间、新闻正文抓取，查不到就如实说没查到，不编数据。
- **多源兜底**：天气（wttr.in → Open-Meteo）、股价（Yahoo → 腾讯行情）、
  新闻（Google News RSS → Bing News RSS）、搜索（Tavily → Serper → Google News → 维基百科），
  一个源挂了自动换下一个；同类查询还带内存缓存，省调用、避限流。
- **群签到积分**：群里 `@机器人` 发「签到」每天打卡记分，连续签到有加分，
  「积分」「排行榜」本地秒回，不走大模型、不花钱。
- **内容安全**：输入输出两层关键词过滤（7 类），只拦明确违规的，不误拦正常聊天。
- **新闻正文**：搜新闻只给标题时，说“第 3 条”能直接抓原文正文看详情，
  Trafilatura 优先，抓不到就用多家报道摘要拼详情。
- **耗时统计**：群里问“回复花了多久”看上一条的耗时，`/耗时` 看统计。
- **长文分段**：长回复按 300 字分段发，最多 5 条，不断句。
- **对话记忆**：每群 / 每单聊记最近 10 轮对话，1 小时没说话就清空；
  群里没 `@` 的话也记下来当上下文，供下次参考。

要图功能默认关闭，想开按 [docs/image-backend.md](docs/image-backend.md) 接自己的图片后端。

## 快速开始

### 1. 在 q.qq.com 注册机器人

1. 去 [q.qq.com](https://q.qq.com) 注册机器人，完成个人实名认证。
2. 记下 AppID 和 AppSecret。
3. 开发设置里开好订阅（Intents）：
   - 群聊、单聊消息：`public_messages`
   - 频道消息：`public_guild_messages`
4. 沙箱配置：把你自己的 QQ 号、测试群加进去；服务范围打开“允许被添加 / 使用”。
5. 申请一个 DeepSeek Key：[platform.deepseek.com](https://platform.deepseek.com) 注册后在 API Keys 里创建。

个人主体只能加自己是群主 / 管理员的群，先在沙箱里测通再提审上线。

### 2. 填配置

```bash
git clone https://github.com/<你>/qq-deepseek-bot.git
cd qq-deepseek-bot
cp .env.example .env
# 用编辑器打开 .env，填 AppID、AppSecret、DeepSeek Key，改 BOT_NAME
```

### 3. 运行

```bash
./run.sh
# 看到“机器人已上线”就说明连上了
```

也可以手动跑：

```bash
python3 -m venv venv
./venv/bin/pip install -r requirements.txt
./venv/bin/python bot.py
```

### 4. 测试

1. 私聊机器人发 `你好` / `/help` / `/ping`。
2. 拉机器人进你当群主的测试群，`@它` 发 `你好`。
3. 都通了，再去提审上线。

收不到消息，先查这 3 个：后台 Intents 没开、沙箱没加这个 QQ / 群、`.env` 里的
AppID / Secret 填错了。

### 5. 常驻运行（可选）

```bash
# 改 qqbot.service 里的 User、WorkingDirectory、ExecStart 成你的实际路径
sudo cp qqbot.service /etc/systemd/system/qqbot.service
sudo systemctl daemon-reload
sudo systemctl enable --now qqbot
# 看日志：journalctl -u qqbot -f
```

保活（每 5 分钟检查一次，没跑就拉起来）和每周清理可以加 cron：

```bash
*/5 * * * * /opt/qq-deepseek-bot/keepalive.sh >> /opt/qq-deepseek-bot/keepalive.log 2>&1
0 3 * * 0 /opt/qq-deepseek-bot/cleanup.sh >> /opt/qq-deepseek-bot/cleanup.log 2>&1
```

## 使用示例

以下输出为格式示例，不是实时数据。群里用要先 `@机器人`，私聊直接发就行。

| 输入 | 输出 |
|---|---|
| `/help` | 我会这些：/ping、/help、签到、积分、排行榜、/耗时……（完整帮助） |
| `/ping` | `pong! 我在线。` |
| `你好` | `你好小明！我是 Test，发 /help 看看我会什么。` |
| `复读 明天不上班` | `明天不上班` |
| `北京今天天气怎么样` | `北京 当前 5°C，多云，体感 3°C，湿度 40%，风速 12 km/h，降水 0 mm` |
| `纽约和旧金山天气` | 两座城市的天气各回一行 |
| `英伟达股价` | `NVDA 当前 $155.46，较昨日 +0.68（+0.44%）（美东时间 11-17 16:00，北京时间）` |
| `今日时事` | `今天时事 Top 5：1. …… 2. ……`（只给标题） |
| `第三条` / `展开第三条` | 抓第三条新闻的正文：标题、来源、正文（抓不到正文时给多家报道摘要） |
| `APEC 议程` | 联网搜索后组织成的回答，带来源 |
| `现在几点` | `现在北京时间 2026年12月1日 23:27，星期二` |
| `签到`（群里 @机器人） | `✅ 签到成功！小明 今天 +10 积分，累计签到 1 天，总积分 10 分。明天再来，连续签到有加分～` |
| `积分` | `📊 小明：总积分 10 分｜连续签到 1 天｜累计签到 1 天（上次签到 2026-12-01）` |
| `排行榜` | `🏆 本群积分榜：1. 小明 10 分（连续 1 天，累计 1 天）……` |
| `回复花了多久` | `上一条“你好”，我从收到到发出去花了约 2.5 秒。文字是直接调 DeepSeek，一般 2-3 秒。` |
| `/耗时` | `耗时统计：上次：约 2.5 秒（文字） 平均：约 2.8 秒 共记了 12 条` |
| `来张猫图` | 默认回 `画图功能现在没开，要接图片后端请看 docs/image-backend.md……` |

直接 `@机器人` 说话也会回：闲聊走 DeepSeek，问实时问题会自动调工具查数据。

## 配置说明

`.env` 里就这几项，`BOT_MODE` 和搜索 Key 不填也有默认值：

| 变量 | 必填 | 说明 |
|---|---|---|
| `QQBOT_APP_ID` | 是 | q.qq.com 后台的 AppID |
| `QQBOT_APP_SECRET` | 是 | q.qq.com 后台的 AppSecret，不要发给别人、不要提交到仓库 |
| `BOT_NAME` | 否 | 机器人名字，默认 `Test`，群里 @的名字和自我介绍都用它 |
| `BOT_MODE` | 否 | `deepseek`（默认，文字走 DeepSeek）/ `local`（全部本地回复，不调 DeepSeek） |
| `DEEPSEEK_API_KEY` | 文字聊天必填 | platform.deepseek.com 的 Key；没填时只回本地指令，聊天回一句兜底话 |
| `TAVILY_API_KEY` | 否 | tavily.com，免费版每月 1000 次；不配就跳过 |
| `SERPER_API_KEY` | 否 | serper.dev，注册送 2500 次免费查询；不配就跳过 |

搜索只用免费层：Tavily / Serper 不配时，自动走免费的 Google News RSS +
维基百科，一分钱不用花。

## 目录结构

```
qq-deepseek-bot/
├── bot.py                    # 主程序：收消息、分流、调 DeepSeek、工具层、发消息
├── checkin.py                # 群签到记分（SQLite 本地存）
├── safety.py                 # 内容安全：输入输出两层关键词过滤
├── article.py                # 新闻正文抓取（Trafilatura 优先，正则回退）
├── latency.py                # 回复耗时统计
├── image_backend.example.py  # 可选图片后端的示例实现（复制为 image_backend.py 才生效）
├── requirements.txt          # 依赖：qq-botpy-v2、trafilatura（已注明版本）
├── .env.example              # 配置模板，复制为 .env 后填
├── run.sh                    # 一键安装 + 运行（首次部署）
├── start-bot.sh              # 启动脚本（systemd 和 keepalive.sh 都调它）
├── keepalive.sh              # 保活：没跑就拉起来
├── cleanup.sh                # 每周清理：轮转 bot.log，清 30 天前的旧文件
├── qqbot.service             # systemd 常驻模板
├── docs/
│   └── image-backend.md      # 图片后端怎么接
├── ARCHITECTURE.md           # 架构说明：分流、工具层、历史、签到、安全、耗时
├── README.md
└── LICENSE                   # MIT
```

运行时还会生成这些本地文件（都在 `.gitignore` 里，不会进仓库）：
`checkin.db`（签到数据）、`latency.json`（耗时统计）、`history/`（对话历史）、
`last_news/`（上次新闻列表）、`bot.log`、`images/`（图片后端生成的图）。

## 费用

- DeepSeek `deepseek-chat` 按量计费，群里日常聊天一次约 0.5–1 分钱；
  简单指令（签到、积分、帮助等）和内容安全都不走大模型，不花钱。
- 天气、股价、新闻、维基百科这些工具源都是免 Key 的免费接口；
  Tavily / Serper 不配 Key 就不用，不花钱。
- QQ 开放平台个人主体免费。

## 注意事项

- AppSecret 和 DeepSeek Key 是密钥，只填在你自己机器的 `.env` 里，
  不要发群里、不要截图、不要提交到公开仓库。
- 个人主体只能加自己是群主 / 管理员的群，提审前先在沙箱里测通。
- 机器人只回 `@` 它的消息和私聊，群里没 `@` 的话只记上下文、不回复。
- 对话历史每群单独记最近 10 轮，1 小时没说话就清空，不会把很久以前的话题接回来。
- 内容安全是关键词过滤，不是万能的，正式用之前先按你的群规改 `safety.py` 里的词表。

## 许可证

MIT，见 [LICENSE](LICENSE)。
