#!/bin/bash
# 检查机器人是否在跑，没跑就拉起来。给 cron / systemd watchdog 用。
# 用法：./keepalive.sh   返回 0 表示在跑或刚拉起，1 表示启动失败
# cron 示例（每 5 分钟）：
#   */5 * * * * /opt/qq-deepseek-bot/keepalive.sh >> /opt/qq-deepseek-bot/keepalive.log 2>&1
cd "$(dirname "$0")"
if pgrep -f "python [b]ot.py" >/dev/null 2>&1; then
  echo "running"
  exit 0
fi
echo "not running, starting..."
nohup ./start-bot.sh >> bot.log 2>&1 &
sleep 15
if pgrep -f "python [b]ot.py" >/dev/null 2>&1; then
  echo "started"
  exit 0
else
  echo "failed to start, see bot.log"
  tail -20 bot.log 2>/dev/null || true
  exit 1
fi
