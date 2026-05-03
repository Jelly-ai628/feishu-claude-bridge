"""
飞书 × Claude Code Bridge
通过 lark-cli event +subscribe 接收消息，claude CLI 回复。
纯 subprocess 方案。

启动：python3 -u bridge.py
"""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import traceback

LARK_CLI = shutil.which("lark-cli") or "lark-cli"
CLAUDE_CLI = shutil.which("claude") or "claude"

SEEN_MIDS: set[str] = set()
MAX_SEEN = 200
MAX_MSG_AGE = 60  # 秒
CHAT_LOCKS: dict[str, asyncio.Lock] = {}
_sessions: dict[str, str] = {}  # user_id -> session_id


def log(msg: str):
    print(f"[bridge {time.strftime('%H:%M:%S')}] {msg}", flush=True)


def cleanup_stale():
    try:
        result = subprocess.run(
            ["pgrep", "-f", "lark-cli.*event.*subscribe"],
            capture_output=True, text=True,
        )
        pids = [p.strip() for p in result.stdout.strip().split("\n") if p.strip()]
        for pid_str in pids:
            try:
                pid = int(pid_str)
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except Exception:
                try:
                    os.kill(int(pid_str), signal.SIGKILL)
                except Exception:
                    pass
        if pids:
            log(f"清理了 {len(pids)} 个残留进程")
    except Exception:
        pass


async def run_claude(prompt: str, session_id: str | None = None) -> tuple[str, str | None]:
    """调用 claude CLI"""
    cmd = [
        CLAUDE_CLI,
        "--print",
        "--output-format", "stream-json",
        "--verbose",
        "--include-partial-messages",
        "--dangerously-skip-permissions",
    ]
    if session_id:
        cmd += ["--resume", session_id]

    env = os.environ.copy()
    env.pop("CLAUDECODE", None)

    log(f"调用 Claude (session={session_id or 'new'})")

    proc = await asyncio.create_subprocess_exec(
        *cmd,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        cwd=os.path.expanduser("~"),
        env=env,
    )

    proc.stdin.write((prompt + "\n").encode())
    await proc.stdin.drain()
    proc.stdin.close()

    full_text = ""
    new_session_id = session_id

    try:
        while True:
            raw = await asyncio.wait_for(proc.stdout.readline(), timeout=900)
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").strip()
            if not line:
                continue
            try:
                data = json.loads(line)
            except json.JSONDecodeError:
                continue

            t = data.get("type")
            if t == "system":
                sid = data.get("session_id")
                if sid:
                    new_session_id = sid
            elif t == "result":
                result = data.get("result", "")
                if isinstance(result, str):
                    full_text = result
                elif isinstance(result, list):
                    parts = []
                    for item in result:
                        if isinstance(item, dict) and item.get("type") == "text":
                            parts.append(item.get("text", ""))
                    full_text = "".join(parts)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        full_text = full_text or "(Claude 执行超时)"

    await proc.wait()
    log(f"Claude 完成 (len={len(full_text)}, session={new_session_id})")
    return full_text.strip(), new_session_id


async def process_message(evt: dict):
    """处理单条消息"""
    # 尝试多种事件格式
    inner = evt.get("event", evt)
    msg = inner.get("message", inner)

    message_id = msg.get("message_id", "")
    chat_type = msg.get("chat_type", "")
    content_raw = msg.get("content", "")
    sender = inner.get("sender", {})
    sender_id = sender.get("sender_id", {}) if isinstance(sender, dict) else {}
    user_id = sender_id.get("open_id", "")

    log(f"收到事件: type={msg.get('message_type','?')} chat={chat_type} mid={message_id[:20] if message_id else 'N/A'}")

    if not user_id or not message_id:
        log(f"跳过: 缺 user_id={bool(user_id)} message_id={bool(message_id)}")
        return

    if chat_type != "p2p":
        log(f"跳过: 非私聊 ({chat_type})")
        return

    # 去重
    if message_id in SEEN_MIDS:
        log(f"跳过: 重复消息")
        return
    SEEN_MIDS.add(message_id)
    if len(SEEN_MIDS) > MAX_SEEN:
        SEEN_MIDS.clear()

    # 解析文本
    if isinstance(content_raw, str):
        try:
            content = json.loads(content_raw)
        except json.JSONDecodeError:
            content = {"text": content_raw}
    else:
        content = content_raw

    msg_type = msg.get("message_type", "")
    if msg_type != "text":
        log(f"跳过: 非文本 ({msg_type})")
        return

    text = content.get("text", "").strip() if isinstance(content, dict) else str(content).strip()
    if not text:
        return

    log(f"处理消息: {text[:80]}")

    # Per-user 锁
    if user_id not in CHAT_LOCKS:
        CHAT_LOCKS[user_id] = asyncio.Lock()

    async with CHAT_LOCKS[user_id]:
        try:
            await _handle(user_id, message_id, text)
        except Exception as e:
            log(f"处理异常: {traceback.format_exc()}")


async def _handle(user_id: str, message_id: str, text: str):
    """核心处理：调 Claude，回复"""
    sid = _sessions.get(user_id)
    try:
        reply, new_sid = await run_claude(text, session_id=sid)
    except Exception as e:
        reply = f"❌ Claude 调用失败: {e}"
        new_sid = None

    if new_sid:
        _sessions[user_id] = new_sid

    # 飞书文本消息限制约 4096 字符，截断
    if len(reply) > 4000:
        reply = reply[:4000] + "\n\n...(内容过长已截断)"

    await _lark_send_text(message_id, reply)


async def _lark_send_text(message_id: str, text: str):
    """通过 lark-cli 发送/更新回复"""
    import tempfile
    # 用临时文件传文本避免 shell 注入
    tmp = os.path.join(tempfile.gettempdir(), f"lark-reply-{os.getpid()}.txt")
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(text)

    # 先尝试更新已有回复，失败则发新回复
    # lark-cli 不支持直接编辑消息，直接用 +messages-send 发到同一个 chat
    # 最简单的方式：用 +messages-reply 的 --reply-in-thread
    cmd = [
        LARK_CLI, "im", "+messages-reply",
        "--message-id", message_id,
        "--text", text,
        "--as", "bot",
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            err = stderr.decode()[:300] if stderr else "unknown"
            log(f"回复失败: {err}")
            # 尝试直接用文本文件方式
            try:
                result = json.loads(stdout.decode()) if stdout else {}
            except json.JSONDecodeError:
                pass
        else:
            # 解析结果
            result_text = stdout.decode()[:200] if stdout else ""
            log(f"回复成功: {result_text}")
    except Exception as e:
        log(f"回复异常: {traceback.format_exc()}")


async def run_bridge():
    """主循环：启动 lark-cli subscribe 并处理事件"""
    cmd = [
        LARK_CLI, "event", "+subscribe",
        "--as", "bot",
        "--quiet",
        "--force",
        "--event-types", "im.message.receive_v1",
    ]

    while True:
        cleanup_stale()
        log("启动 lark-cli event +subscribe...")

        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,  # keep stdin open
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )

        # stderr reader thread
        async def read_stderr():
            try:
                while True:
                    line = await proc.stderr.readline()
                    if not line:
                        break
                    text = line.decode("utf-8", errors="replace").strip()
                    if text and "SDK Info" not in text and "connected to" not in text:
                        log(f"[lark-cli] {text}")
            except Exception:
                pass
        asyncio.create_task(read_stderr())

        # 等启动
        await asyncio.sleep(3)
        if proc.returncode is not None:
            log(f"启动失败 (exit={proc.returncode})，10s 后重试")
            await asyncio.sleep(10)
            continue

        log("WebSocket 已连接，等待消息...")

        # 读取事件
        try:
            while True:
                raw = await asyncio.wait_for(proc.stdout.readline(), timeout=600)
                if not raw:
                    log("stdout EOF，准备重连")
                    break
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                try:
                    evt = json.loads(line)
                except json.JSONDecodeError:
                    log(f"非JSON: {line[:100]}")
                    continue

                # 判断事件类型
                header = evt.get("header", {})
                event_type = header.get("event_type", "")
                if "im.message" in event_type or evt.get("event", {}).get("message"):
                    asyncio.create_task(process_message(evt))
                else:
                    log(f"跳过事件类型: {event_type or 'unknown'} keys={list(evt.keys())[:3]}")
        except asyncio.TimeoutError:
            log("10分钟无事件，主动重连")
        except Exception as e:
            log(f"读取异常: {e}")

        # 清理
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=5)
        except Exception:
            proc.kill()

        log("10s 后重连...")
        await asyncio.sleep(10)


def main():
    cleanup_stale()
    log(f"启动 bridge (lark-cli={LARK_CLI}, claude={CLAUDE_CLI})")
    asyncio.run(run_bridge())


if __name__ == "__main__":
    main()
