"""
使用 ClaudeSDKClient 实现与 Claude 的对话交互，支持调用 skill
运行环境: conda activate claude

Skills 是 Claude Code 的扩展功能，可以通过以下方式调用:
1. 自然语言描述任务，Claude 会自动识别并调用合适的 skill
2. 使用 /skill-name 格式明确指定 skill (如 /page-index)

测试用例: 拆分material目录下的参考文献

运行方式:
    conda activate claude
    python chat_with_skill.py                           # 运行默认测试用例
    python chat_with_skill.py "你的查询"                # 单次查询
    python chat_with_skill.py --interactive             # 交互模式
    python chat_with_skill.py --server                  # 启动 FastAPI 服务
    python chat_with_skill.py --server --port 8000      # 指定端口启动服务

配置说明 (优先级从高到低):
    环境变量 (在 ~/.zshrc 或 ~/.bashrc 中设置):
    - ANTHROPIC_MODEL: 模型名称 (如 "glm-5", "claude-sonnet-4-20250514")
    - ANTHROPIC_AUTH_TOKEN: API 认证令牌
    - ANTHROPIC_BASE_URL: API 基础 URL (用于自定义 API 端点)
    - API_TIMEOUT_MS: API 超时时间(毫秒)

    用户设置文件 (~/.claude/settings.json):
    - model: 模型名称

    默认值: sonnet

其他配置:
    - system_prompt: 使用 claude_code 预设，与 CLI 一致
    - setting_sources: 加载 user/project/local 三级设置（包括 skills）
    - cwd: 使用脚本所在目录作为工作目录

FastAPI 流式接口:
    POST /chat/stream
    请求体: {"prompt": "你的查询", "verbose": true}
    返回: Server-Sent Events (SSE) 流式响应
"""

import asyncio
import json
import os
from pathlib import Path
from typing import AsyncGenerator

# 移除无效的 ANTHROPIC_API_KEY，避免覆盖 settings.json 里的有效 token
os.environ.pop("ANTHROPIC_API_KEY", None)
# 允许在 Claude Code 会话中嵌套运行
if "CLAUDECODE" in os.environ:
    del os.environ["CLAUDECODE"]

from claude_agent_sdk import query as sdk_query
from claude_agent_sdk.types import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    ToolUseBlock,
    ToolResultBlock,
)


def load_env_config() -> dict:
    """
    从环境变量读取 Claude API 配置
    支持的环境变量:
    - ANTHROPIC_AUTH_TOKEN: API 认证令牌
    - ANTHROPIC_BASE_URL: API 基础 URL
    - ANTHROPIC_MODEL: 模型名称
    - API_TIMEOUT_MS: API 超时时间(毫秒)
    """
    config = {}

    # API 认证令牌
    if os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        config["auth_token"] = os.environ["ANTHROPIC_AUTH_TOKEN"]

    # API 基础 URL
    if os.environ.get("ANTHROPIC_BASE_URL"):
        config["base_url"] = os.environ["ANTHROPIC_BASE_URL"]

    # 模型名称
    if os.environ.get("ANTHROPIC_MODEL"):
        config["model"] = os.environ["ANTHROPIC_MODEL"]

    # API 超时时间
    if os.environ.get("API_TIMEOUT_MS"):
        try:
            config["timeout_ms"] = int(os.environ["API_TIMEOUT_MS"])
        except ValueError:
            pass

    return config


def load_user_settings() -> dict:
    """
    从 ~/.claude/settings.json 读取用户设置
    """
    settings_path = Path.home() / ".claude" / "settings.json"
    if settings_path.exists():
        try:
            with open(settings_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"警告: 无法读取用户设置 {settings_path}: {e}")
    return {}


def get_model_name() -> str:
    """
    获取模型名称，优先级:
    1. 环境变量 ANTHROPIC_MODEL
    2. ~/.claude/settings.json 中的 model 设置
    3. 默认值 "sonnet"
    """
    # 首先检查环境变量
    if os.environ.get("ANTHROPIC_MODEL"):
        return os.environ["ANTHROPIC_MODEL"]

    # 然后检查 settings.json
    user_settings = load_user_settings()
    return user_settings.get("model", "sonnet")


def create_claude_options(cwd: str = None) -> ClaudeAgentOptions:
    """
    创建与 Claude Code CLI 一致的配置选项

    Args:
        cwd: 工作目录，默认为脚本所在目录
    """
    # 读取环境变量配置
    env_config = load_env_config()

    # 读取用户设置
    user_settings = load_user_settings()

    # 获取模型名称（优先使用环境变量）
    model = get_model_name()

    # 获取工作目录
    if cwd is None:
        cwd = os.path.dirname(os.path.abspath(__file__))

    # 打印配置信息
    print(f"[配置] 模型: {model}")
    print(f"[配置] 工作目录: {cwd}")
    print(f"[配置] 设置源: user, project, local")
    if env_config.get("base_url"):
        print(f"[配置] API Base URL: {env_config['base_url']}")
    if env_config.get("auth_token"):
        token_display = env_config['auth_token'][:20] + "..." if len(env_config['auth_token']) > 20 else env_config['auth_token']
        print(f"[配置] Auth Token: {token_display}")

    # 构建选项
    options = ClaudeAgentOptions(
        # 使用配置的模型
        model=model,
        # 使用 claude_code 预设系统提示，与 CLI 完全一致
        system_prompt={
            "type": "preset",
            "preset": "claude_code",
        },
        # 加载所有设置源（包括 skills、hooks 等）
        setting_sources=["user", "project", "local"],
        # 设置工作目录
        cwd=cwd,
        # 自动授权所有操作
        permission_mode="bypassPermissions",
    )

    # 如果环境变量中有配置，设置额外的环境变量给子进程
    # SDK 会自动读取这些环境变量
    if env_config.get("auth_token"):
        os.environ["ANTHROPIC_AUTH_TOKEN"] = env_config["auth_token"]
    if env_config.get("base_url"):
        os.environ["ANTHROPIC_BASE_URL"] = env_config["base_url"]

    return options


def format_tool_input(tool_name: str, tool_input: dict, max_length: int = 500) -> str:
    """
    格式化工具输入参数，截断过长内容

    Args:
        tool_name: 工具名称
        tool_input: 工具输入参数
        max_length: 每个参数值的最大显示长度
    """
    lines = []
    for key, value in tool_input.items():
        if isinstance(value, str):
            display_value = value
            if len(display_value) > max_length:
                display_value = display_value[:max_length] + f"... (共{len(value)}字符)"
        else:
            display_value = json.dumps(value, ensure_ascii=False, indent=2)
            if len(display_value) > max_length:
                display_value = display_value[:max_length] + f"... (已截断)"
        lines.append(f"    {key}: {display_value}")
    return "\n".join(lines)


def format_tool_result(content, max_length: int = 1000) -> str:
    """
    格式化工具执行结果

    Args:
        content: 工具返回的内容 (可能是字符串、列表或其他类型)
        max_length: 结果的最大显示长度
    """
    if content is None:
        return "    (无返回内容)"

    if isinstance(content, str):
        result = content
    elif isinstance(content, list):
        # 处理内容块列表
        parts = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text":
                    parts.append(item.get("text", ""))
                else:
                    parts.append(json.dumps(item, ensure_ascii=False))
            elif hasattr(item, "text"):
                parts.append(item.text)
            else:
                parts.append(str(item))
        result = "\n".join(parts)
    else:
        result = str(content)

    # 截断过长内容
    if len(result) > max_length:
        result = result[:max_length] + f"\n    ... (共{len(result)}字符，已截断)"

    # 添加缩进
    lines = result.split("\n")
    return "\n".join(f"    {line}" for line in lines)


async def chat_with_skill(prompt: str, verbose: bool = True):
    options = create_claude_options()

    print(f"\n{'='*60}")
    print(f"查询: {prompt}")
    print(f"{'='*60}\n")

    print("Claude: ", end="", flush=True)
    async for msg in sdk_query(prompt=prompt, options=options):
        if isinstance(msg, AssistantMessage):
            for block in msg.content:
                if isinstance(block, TextBlock):
                    print(block.text, end="", flush=True)
                elif isinstance(block, ToolUseBlock):
                    if verbose:
                        print(f"\n{'─'*50}", flush=True)
                        print(f"[调用工具: {block.name}]", flush=True)
                        print(f"  工具ID: {block.id}", flush=True)
                        if block.input:
                            print(f"  输入参数:", flush=True)
                            print(format_tool_input(block.name, block.input), flush=True)
                        print(f"{'─'*50}", flush=True)
                elif isinstance(block, ToolResultBlock):
                    if verbose:
                        print(f"\n{'─'*50}", flush=True)
                        print(f"[工具执行结果] ID: {block.tool_use_id}", flush=True)
                        if hasattr(block, "is_error") and block.is_error:
                            print(f"  状态: 错误", flush=True)
                        else:
                            print(f"  状态: 成功", flush=True)
                        print(f"  返回内容:", flush=True)
                        print(format_tool_result(block.content), flush=True)
                        print(f"{'─'*50}", flush=True)
        elif isinstance(msg, ResultMessage):
            print(f"\n\n{'='*60}")
            print(f"[完成] 耗费: ${msg.total_cost_usd:.4f}")
            print(f"{'='*60}\n")


async def interactive_chat():
    """交互式对话，支持 skill 调用"""
    options = create_claude_options()

    print("\n" + "=" * 60)
    print("Claude 交互对话 (支持 Skill 调用)")
    print("=" * 60)
    print("\n可用 Skills:")
    print("  - /page-index : 拆分参考文献并创建索引")
    print("  - /xlsx       : 处理 Excel 文件")
    print("  - /docx       : 处理 Word 文档")
    print("  - /web-search : 网络搜索")
    print("\n提示: 可以直接描述任务，Claude 会自动选择合适的 skill")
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

        cur_options = options
        if claude_session_id:
            cur_options = ClaudeAgentOptions(
                model=options.model,
                system_prompt=options.system_prompt,
                setting_sources=options.setting_sources,
                cwd=options.cwd,
                permission_mode=options.permission_mode,
                resume=claude_session_id,
            )

        print("Claude: ", end="", flush=True)
        async for msg in sdk_query(prompt=user_input, options=cur_options):
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        print(block.text, end="", flush=True)
                    elif isinstance(block, ToolUseBlock):
                        print(f"\n{'─'*50}", flush=True)
                        print(f"[调用工具: {block.name}]", flush=True)
                        print(f"  工具ID: {block.id}", flush=True)
                        if block.input:
                            print(f"  输入参数:", flush=True)
                            print(format_tool_input(block.name, block.input), flush=True)
                        print(f"{'─'*50}", flush=True)
                    elif isinstance(block, ToolResultBlock):
                        print(f"\n{'─'*50}", flush=True)
                        print(f"[工具执行结果] ID: {block.tool_use_id}", flush=True)
                        if hasattr(block, "is_error") and block.is_error:
                            print(f"  状态: 错误", flush=True)
                        else:
                            print(f"  状态: 成功", flush=True)
                        print(f"  返回内容:", flush=True)
                        print(format_tool_result(block.content), flush=True)
                        print(f"{'─'*50}", flush=True)
            elif isinstance(msg, ResultMessage):
                if msg.session_id:
                    claude_session_id = msg.session_id
                print(f"\n[耗费: ${msg.total_cost_usd:.4f}]\n")


async def stream_chat_generator(prompt: str, verbose: bool = True) -> AsyncGenerator[str, None]:
    """
    流式聊天生成器，用于 FastAPI StreamingResponse

    Args:
        prompt: 用户输入的查询内容
        verbose: 是否包含详细的工具调用信息

    Yields:
        SSE 格式的事件数据
    """
    options = create_claude_options()

    # 发送开始事件
    yield f"data: {json.dumps({'type': 'start', 'prompt': prompt}, ensure_ascii=False)}\n\n"

    try:
        async for msg in sdk_query(prompt=prompt, options=options):
            if isinstance(msg, AssistantMessage):
                for block in msg.content:
                    if isinstance(block, TextBlock):
                        event_data = {
                            "type": "text",
                            "content": block.text
                        }
                        yield f"data: {json.dumps(event_data, ensure_ascii=False)}\n\n"

                    elif isinstance(block, ToolUseBlock):
                        if verbose:
                            event_data = {
                                "type": "tool_use",
                                "tool_name": block.name,
                                "tool_id": block.id,
                                "input": block.input if block.input else {}
                            }
                            yield f"data: {json.dumps(event_data, ensure_ascii=False)}\n\n"

                    elif isinstance(block, ToolResultBlock):
                        if verbose:
                            is_error = hasattr(block, "is_error") and block.is_error
                            content = block.content
                            if isinstance(content, list):
                                parts = []
                                for item in content:
                                    if isinstance(item, dict) and item.get("type") == "text":
                                        parts.append(item.get("text", ""))
                                    elif hasattr(item, "text"):
                                        parts.append(item.text)
                                    else:
                                        parts.append(str(item))
                                content = "\n".join(parts)
                            elif content is None:
                                content = ""

                            event_data = {
                                "type": "tool_result",
                                "tool_use_id": block.tool_use_id,
                                "is_error": is_error,
                                "content": str(content)[:2000]
                            }
                            yield f"data: {json.dumps(event_data, ensure_ascii=False)}\n\n"

            elif isinstance(msg, ResultMessage):
                event_data = {
                    "type": "done",
                    "total_cost_usd": msg.total_cost_usd
                }
                yield f"data: {json.dumps(event_data, ensure_ascii=False)}\n\n"

    except Exception as e:
        error_data = {
            "type": "error",
            "message": str(e)
        }
        yield f"data: {json.dumps(error_data, ensure_ascii=False)}\n\n"


def create_fastapi_app():
    """
    创建 FastAPI 应用
    """
    from fastapi import FastAPI, HTTPException
    from fastapi.middleware.cors import CORSMiddleware
    from fastapi.responses import StreamingResponse
    from pydantic import BaseModel

    app = FastAPI(
        title="Claude Chat with Skill API",
        description="使用 Claude SDK 实现的流式对话 API，支持 Skill 调用",
        version="1.0.0"
    )

    # 添加 CORS 中间件
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    class ChatRequest(BaseModel):
        prompt: str
        verbose: bool = True

    class ChatResponse(BaseModel):
        message: str

    @app.get("/")
    async def root():
        return {
            "service": "Claude Chat with Skill API",
            "version": "1.0.0",
            "endpoints": {
                "/chat/stream": "POST - 流式对话接口 (SSE)",
                "/health": "GET - 健康检查"
            }
        }

    @app.get("/health")
    async def health_check():
        return {"status": "healthy"}

    @app.post("/chat/stream")
    async def chat_stream(request: ChatRequest):
        """
        流式对话接口

        使用 Server-Sent Events (SSE) 返回流式响应

        事件类型:
        - start: 开始处理
        - text: 文本内容
        - tool_use: 工具调用
        - tool_result: 工具执行结果
        - done: 完成
        - error: 错误
        """
        if not request.prompt.strip():
            raise HTTPException(status_code=400, detail="prompt 不能为空")

        return StreamingResponse(
            stream_chat_generator(request.prompt, request.verbose),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # 禁用 nginx 缓冲
            }
        )

    return app


async def main(project_name):
    """主函数 - 测试 skill 调用"""
    import sys

    if len(sys.argv) > 1:
        # 命令行参数模式
        if sys.argv[1] == "--server":
            # 启动 FastAPI 服务
            import uvicorn
            port = 8000
            if "--port" in sys.argv:
                port_idx = sys.argv.index("--port")
                if port_idx + 1 < len(sys.argv):
                    port = int(sys.argv[port_idx + 1])

            print(f"\n启动 FastAPI 服务，端口: {port}")
            print(f"API 文档: http://localhost:{port}/docs")
            print(f"流式接口: POST http://localhost:{port}/chat/stream")

            app = create_fastapi_app()
            config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="info")
            server = uvicorn.Server(config)
            await server.serve()
        elif sys.argv[1] == "--interactive":
            await interactive_chat()
        else:
            query = " ".join(sys.argv[1:])
            await chat_with_skill(query)
    else:
        # 测试用例: 拆分material目录下的参考文献
        test_query = "/professor-extractor https://sie.bit.edu.cn/szdw/jsml/txjsyjsj/index.htm"
        await chat_with_skill(test_query)


if __name__ == "__main__":
    asyncio.run(main(project_name="项目申请书"))
