#!/bin/bash
set -e

echo "🚀 飞书 Claude Bridge 一键部署"
echo "================================"
echo ""

# 检查依赖
check_cmd() {
    if ! command -v "$1" &>/dev/null; then
        echo "❌ 缺少依赖: $1"
        exit 1
    fi
}
check_cmd python3
check_cmd claude
check_cmd lark-cli

# 配置
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
[ -f "$SCRIPT_DIR/.env" ] || { echo "❌ 请先创建 .env 文件 (参考 .env.example)"; exit 1; }

# 更新 plist 路径
WHICH_PYTHON=$(which python3)
PLIST_SRC="$SCRIPT_DIR/deploy/feishu-bridge.plist"
PLIST_DST="$HOME/Library/LaunchAgents/com.feishu-bridge.plist"

sed "s|/Library/Frameworks/Python.framework/Versions/.*/bin/python3|$WHICH_PYTHON|g" "$PLIST_SRC" | \
sed "s|YOUR_USERNAME|$USER|g" > /tmp/feishu-bridge.plist
cp /tmp/feishu-bridge.plist "$PLIST_DST"

# 停止旧服务
launchctl unload "$PLIST_DST" 2>/dev/null || true

# 启动新服务
launchctl load "$PLIST_DST"

echo ""
echo "✅ 部署完成！"
echo "   日志: $SCRIPT_DIR/stdout.log"
echo "   状态: launchctl list | grep feishu-bridge"
echo ""
echo "   现在去飞书给你的机器人发消息测试吧 🎉"
