#!/bin/bash
# 启动 QQ 机器人：进脚本所在目录，用 venv 里的 Python 跑 bot.py。
# .env 由 bot.py 自己读，不用在这里 source。
set -e
cd "$(dirname "$0")"
if [ -x ./venv/bin/python ]; then
  exec ./venv/bin/python bot.py
else
  exec python3 bot.py
fi
