#!/bin/bash
# 一键安装 + 运行（首次部署用）：建 venv、装依赖、跑机器人
set -e
cd "$(dirname "$0")"
if [ ! -x ./venv/bin/python ]; then
  python3 -m venv venv
fi
./venv/bin/pip install -r requirements.txt
./venv/bin/python bot.py
