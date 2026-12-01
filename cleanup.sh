#!/bin/bash
# QQ 机器人定期清理（每周跑一次即可）
# 只清理可再生的日志和旧文件，绝不动 checkin.db、.env、venv、bot.py。
# 用法：在机器人目录里跑 ./cleanup.sh
# cron 示例（每周日 03:00）：
#   0 3 * * 0 /opt/qq-deepseek-bot/cleanup.sh >> /opt/qq-deepseek-bot/cleanup.log 2>&1
set -u
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR" || exit 1
echo "=== cleanup $(date '+%Y-%m-%d %H:%M:%S') ==="

# 1) bot.log 超过 50MB：把最后 5MB 存档，再原地截断（不换 inode，机器人不用重启也能继续写）
if [ -f bot.log ]; then
    size=$(stat -c%s bot.log)
    echo "bot.log 当前 ${size} 字节"
    if [ "$size" -gt 52428800 ]; then
        stamp=$(date '+%Y%m%d-%H%M')
        tail -c 5242880 bot.log > "bot.log.${stamp}.archive"
        : > bot.log
        echo "bot.log 已轮转，存档 bot.log.${stamp}.archive"
        # 存档只留最新 3 个
        ls -t bot.log.*.archive 2>/dev/null | tail -n +4 | xargs -r rm -f
    fi
fi

# 2) history 和 last_news 里 30 天未更新的文件删掉
#    （对话历史超过 1 小时没说话本来就清空，久文件无用）
for d in history last_news; do
    if [ -d "$d" ]; then
        n=$(find "$d" -type f -mtime +30 | wc -l)
        find "$d" -type f -mtime +30 -delete
        echo "$d 清理 ${n} 个 30 天未更新的文件"
    fi
done

echo "清理完成，checkin.db 和 .env 未动"
df -h . | tail -1
