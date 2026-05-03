# 飞书 × Claude Code Bridge

让 Claude Code 作为飞书机器人的大脑，7×24 小时在线，在飞书私聊中接收消息并智能回复。

## 架构

```
飞书用户 → 飞书服务器 → WebSocket → lark-cli event +subscribe
                                            ↓
                                     bridge.py (Python)
                                            ↓
                                    claude CLI (Claude Code)
                                            ↓
                                     lark-cli im +messages-reply
                                            ↓
飞书用户 ← 飞书服务器 ←──────────────── 回复消息
```

## 前置条件

- macOS（其他系统需调整 launchd 为 systemd/launchctl 等）
- Python 3
- [Claude Code](https://claude.ai/code) CLI（`claude` 命令可用）
- 飞书开放平台应用（需开启机器人能力）

## 快速开始

### 1. 安装飞书 CLI

```bash
# 方式一：手动下载二进制
# 从 https://github.com/larksuite/cli/releases 下载对应架构版本
# 解压后放到 ~/.local/bin/
mkdir -p ~/.local/bin
curl -fsSL "https://github.com/larksuite/cli/releases/download/v1.0.23/lark-cli-1.0.23-darwin-arm64.tar.gz" \
  | tar xz -C ~/.local/bin/

# 方式二：npm 安装（需要 Node.js）
npm install -g @larksuite/cli

# 确保 ~/.local/bin 在 PATH 中
echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.zshrc
source ~/.zshrc
```

### 2. 安装 AI Agent Skills（可选）

为 Claude Code 安装飞书 skills，让对话式操作飞书成为可能：

```bash
# 手动安装（无需 Node.js）
git clone https://github.com/larksuite/cli.git /tmp/lark-cli
cp -r /tmp/lark-cli/skills ~/.claude/skills/

# 或通过 npx（需要 Node.js）
npx skills add larksuite/cli -y -g
```

### 3. 配置飞书应用

```bash
# 创建新应用并获取凭证（需要浏览器配合）
lark-cli config init --new

# 记录输出中的 App ID，去 https://open.feishu.cn/app 获取 App Secret

# 登录授权
lark-cli auth login --recommend

# 验证
lark-cli auth status
```

### 4. 部署 Bridge

```bash
# 克隆项目
git clone https://github.com/YOUR_USERNAME/feishu-claude-bridge.git
cd feishu-claude-bridge

# 配置凭证
cp .env.example .env
# 编辑 .env，填入 FEISHU_APP_ID 和 FEISHU_APP_SECRET

# 启动测试
python3 -u bridge.py
# 看到 "WebSocket 已连接，等待消息..." 表示成功
# 去飞书给机器人发消息测试

# Ctrl+C 停止测试，然后安装为系统服务
```

### 5. 安装 launchd 服务（开机自启）

```bash
# 复制并编辑 plist（修改用户名和路径）
cp deploy/feishu-bridge.plist ~/Library/LaunchAgents/com.feishu-bridge.plist

# 加载服务
launchctl load ~/Library/LaunchAgents/com.feishu-bridge.plist

# 验证
launchctl list | grep feishu-bridge
```

## 工作原理

### bridge.py 核心流程

```
1. 启动 lark-cli event +subscribe --as bot
2. 建立 WebSocket 长连接（自动重连）
3. 收到消息事件 → 解析 JSON
4. 提取文本内容 → 调用 claude CLI
5. Claude CLI 通过 stream-json 输出
6. 收集完整回复 → lark-cli im +messages-reply 回复
7. 支持 session 持久化（同一用户的对话保持上下文）
```

### 关键设计决策

| 决策 | 原因 |
|------|------|
| 纯 subprocess 方案 | 避免 Python SDK 的 HTTP 路由问题（VPN/隧道接口） |
| WebSocket 而非轮询 | 实时性更好，无需频繁请求 |
| launchd 托管 | 开机自启、崩溃自动重启、日志管理 |
| Per-user 串行锁 | 防止同一用户并发请求导致 Claude 混乱 |
| Session 持久化 | 同一用户的对话保持上下文连续性 |

## 常见问题

**Q: bot 收到消息不回复？**

检查日志 `~/lark-suite/bot/stdout.log`。常见原因：
- App Secret 错误
- 机器人未开启或未发布
- 用户未在应用可用范围中

**Q: 回复内容是乱码或截断？**

- Claude 回复过长时自动截断为 4000 字符
- 特殊字符通过 lark-cli 的 `--text` 标志自动转义

**Q: 如何更新 bot？**

```bash
cd ~/lark-suite/bot
launchctl unload ~/Library/LaunchAgents/com.feishu-bridge.plist
git pull
launchctl load ~/Library/LaunchAgents/com.feishu-bridge.plist
```

## 文件结构

```
feishu-claude-bridge/
├── bridge.py              # 核心桥接脚本
├── .env.example           # 环境变量模板
├── .gitignore
├── README.md
└── deploy/
    └── feishu-bridge.plist # launchd 服务配置
```

## 安全

- `.env` 文件包含 App Secret，已加入 `.gitignore`，切勿提交到仓库
- App Secret 也可通过 macOS Keychain 管理
- 建议在飞书开放平台为机器人设置最小必要权限
