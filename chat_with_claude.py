"""
使用 claude_agent_sdk.query() 实现与 Claude 的对话
运行环境: conda activate py311
"""

import asyncio
import os

# ANTHROPIC_API_KEY 若与 settings.json 里的 ANTHROPIC_AUTH_TOKEN 冲突会导致 429，
# 优先让 bundled claude 使用 settings.json 的配置。
os.environ.pop("ANTHROPIC_API_KEY", None)

from claude_agent_sdk import query
from claude_agent_sdk.types import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
)


async def chat_once(prompt: str):
    """单次对话示例"""
    options = ClaudeAgentOptions(permission_mode="bypassPermissions")

    print("Claude: ", end="", flush=True)
    async for msg in query(prompt=prompt, options=options):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    print(block.text, end="", flush=True)
        elif isinstance(msg, ResultMessage):
            print(f"\n\n[完成] 耗费: ${msg.total_cost_usd:.4f}")


async def multi_turn_chat():
    """多轮对话示例 — 通过 resume 保持上下文"""
    options = ClaudeAgentOptions(permission_mode="bypassPermissions")

    print("=== Claude 多轮对话 ===")
    print("输入 'quit' 或 'exit' 退出\n")

    claude_session_id = None

    while True:
        try:
            user_input = input("你: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n再见!")
            break

        if not user_input:
            continue

        if user_input.lower() in ("quit", "exit"):
            print("再见!")
            break

        # 第二轮起通过 resume 续接上下文
        if claude_session_id:
            options = ClaudeAgentOptions(
                permission_mode="bypassPermissions",
                resume=claude_session_id,
            )

        print("Claude: ", end="", flush=True)
        async for msg in query(prompt=user_input, options=options):
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        print(block.text, end="", flush=True)
            elif isinstance(msg, ResultMessage):
                if msg.session_id:
                    claude_session_id = msg.session_id
                print(f"\n[耗费: ${msg.total_cost_usd:.4f}]\n")


async def main():
    query = "/professor-extractor https://sie.bit.edu.cn/szdw/jsml/txjsyjsj/index.htm"
    print("=" * 50)
    print("示例1: 单次对话")
    print("=" * 50)
    await chat_once(query)

if __name__ == "__main__":
    asyncio.run(main())

