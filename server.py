"""
Claude Code Server — HTTP REST API using the Messages API with local tool execution.

The agent loop runs on the server. Tools (bash, web_fetch, read_file, write_file)
are executed locally, making this a "local Claude Code as a service."

Usage:
    ANTHROPIC_API_KEY=sk-...  SERVER_API_KEY=secret  uvicorn server:app

Authentication:
    All endpoints (except /v1/health, /v1/info) require:
        Authorization: Bearer <SERVER_API_KEY>

Endpoints:
    POST   /v1/sessions                       Create a new session
    GET    /v1/sessions                       List sessions
    GET    /v1/sessions/{id}                  Get session info
    DELETE /v1/sessions/{id}                  Delete a session
    POST   /v1/sessions/{id}/messages         Send message, get full response (blocking)
    POST   /v1/sessions/{id}/messages/stream  Send message, stream response (SSE)
    GET    /v1/health                         Health check (no auth)
    GET    /v1/info                           Server metadata (no auth)
"""

import asyncio
import json
import logging
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

import anthropic
import httpx
from fastapi import Depends, FastAPI, HTTPException, Path as PathParam, Security
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

MODEL = "claude-opus-4-6"
MAX_TOKENS = 16384
SESSION_ID_PATTERN = r"^[a-zA-Z0-9_\-]{8,128}$"
MAX_MSG_LEN = 100_000

SYSTEM_PROMPT = """\
You are Claude Code, an AI coding assistant running as a local server.
You have access to the following tools:
- bash: Execute any shell command on the local machine
- web_fetch: Fetch a URL and return its content
- read_file: Read a local file
- write_file: Write content to a local file

You can install Python packages with pip, run scripts, and interact with the local filesystem.
Always be thorough and precise. When asked to extract data or run analysis, complete the task fully."""

TOOLS = [
    {
        "name": "bash",
        "description": "Execute a bash/shell command on the local machine and return stdout+stderr. "
                       "Use this to run scripts, install packages, create files, etc.",
        "input_schema": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The shell command to execute"},
                "timeout": {"type": "integer", "description": "Timeout in seconds (default 60)", "default": 60},
            },
            "required": ["command"],
        },
    },
    {
        "name": "web_fetch",
        "description": "Fetch a URL and return the HTML/text content. "
                       "Useful for scraping web pages.",
        "input_schema": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "The URL to fetch"},
                "max_bytes": {"type": "integer", "description": "Max response bytes (default 100000)"},
            },
            "required": ["url"],
        },
    },
    {
        "name": "read_file",
        "description": "Read a local file and return its contents.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Absolute or relative path to the file"},
            },
            "required": ["path"],
        },
    },
    {
        "name": "write_file",
        "description": "Write content to a local file.",
        "input_schema": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path to write to"},
                "content": {"type": "string", "description": "Content to write"},
            },
            "required": ["path", "content"],
        },
    },
]

# ---------------------------------------------------------------------------
# Global state
# ---------------------------------------------------------------------------

_client: anthropic.AsyncAnthropic | None = None
# Sessions: session_id → {"messages": [...], "created_at": float, "status": str}
_sessions: dict[str, dict] = {}

# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------

_bearer = HTTPBearer()


def _require_auth(creds: HTTPAuthorizationCredentials = Security(_bearer)) -> None:
    server_key = os.environ.get("SERVER_API_KEY", "")
    if not server_key:
        raise HTTPException(status_code=500, detail="SERVER_API_KEY not configured")
    if creds.credentials != server_key:
        raise HTTPException(status_code=401, detail="Unauthorized")


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(app: FastAPI):
    global _client
    # Support both ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN (proxy compat)
    api_key = os.environ.get("ANTHROPIC_AUTH_TOKEN") or os.environ.get("ANTHROPIC_API_KEY")
    if not api_key:
        logger.critical("ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN environment variable is required")
        sys.exit(1)
    _client = anthropic.AsyncAnthropic(api_key=api_key)
    logger.info("Claude Code Server ready (model=%s)", MODEL)
    yield


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------

_allowed_origins = (
    os.environ.get("ALLOWED_ORIGINS", "").split(",")
    if os.environ.get("ALLOWED_ORIGINS")
    else ["*"]
)

app = FastAPI(
    title="Claude Code Server",
    description="HTTP REST API — Claude with local tool execution",
    version="2.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_methods=["GET", "POST", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)

# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------


class MessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=MAX_MSG_LEN)


class SessionOut(BaseModel):
    id: str
    status: str
    created_at: float
    message_count: int


class MessageOut(BaseModel):
    content: str


# ---------------------------------------------------------------------------
# Tool execution
# ---------------------------------------------------------------------------


async def _execute_tool(name: str, tool_input: dict) -> str:
    if name == "bash":
        command = tool_input["command"]
        timeout = int(tool_input.get("timeout", 60))
        logger.info("[tool:bash] %s", command[:120])
        try:
            proc = await asyncio.create_subprocess_shell(
                command,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(
                proc.communicate(), timeout=timeout
            )
            out = stdout.decode(errors="replace")
            err = stderr.decode(errors="replace")
            combined = (out + err).strip()
            return combined[:20000] if combined else "(no output)"
        except asyncio.TimeoutError:
            return f"[timeout after {timeout}s]"
        except Exception as exc:
            return f"[error: {exc}]"

    elif name == "web_fetch":
        url = tool_input["url"]
        max_bytes = int(tool_input.get("max_bytes", 100_000))
        logger.info("[tool:web_fetch] %s", url)
        try:
            async with httpx.AsyncClient(
                timeout=30,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0 Chrome/120.0.0.0"},
            ) as client:
                resp = await client.get(url)
                text = resp.text[:max_bytes]
                return f"[HTTP {resp.status_code}]\n{text}"
        except Exception as exc:
            return f"[fetch error: {exc}]"

    elif name == "read_file":
        path = tool_input["path"]
        logger.info("[tool:read_file] %s", path)
        try:
            with open(path, "r", errors="replace") as f:
                content = f.read(100_000)
            return content
        except Exception as exc:
            return f"[read error: {exc}]"

    elif name == "write_file":
        path = tool_input["path"]
        content = tool_input["content"]
        logger.info("[tool:write_file] %s (%d bytes)", path, len(content))
        try:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            with open(path, "w") as f:
                f.write(content)
            return f"[written {len(content)} bytes to {path}]"
        except Exception as exc:
            return f"[write error: {exc}]"

    return f"[unknown tool: {name}]"


# ---------------------------------------------------------------------------
# Agent loop (streaming)
# ---------------------------------------------------------------------------


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def _require_client() -> anthropic.AsyncAnthropic:
    if _client is None:
        raise HTTPException(status_code=503, detail="Server not initialised")
    return _client


async def _run_agent_stream(session_id: str, user_content: str) -> AsyncIterator[str]:
    """
    Append user message → call Claude → handle tool calls in a loop → stream SSE events.
    """
    client = _require_client()
    session = _sessions.get(session_id)
    if session is None:
        yield _sse({"type": "error", "message": f"Session {session_id} not found"})
        return

    session["status"] = "running"
    messages: list = session["messages"]
    messages.append({"role": "user", "content": user_content})

    try:
        while True:
            response = await client.messages.create(
                model=MODEL,
                max_tokens=MAX_TOKENS,
                system=SYSTEM_PROMPT,
                tools=TOOLS,
                messages=messages,
            )

            # Emit content blocks as SSE events
            for block in response.content:
                if block.type == "text":
                    yield _sse({"type": "text", "text": block.text})
                elif block.type == "tool_use":
                    yield _sse({
                        "type": "tool_use",
                        "id": block.id,
                        "tool": block.name,
                        "input": block.input,
                    })

            messages.append({"role": "assistant", "content": response.content})

            if response.stop_reason == "end_turn":
                yield _sse({"type": "done", "stop_reason": "end_turn"})
                break

            if response.stop_reason == "tool_use":
                tool_results = []
                for block in response.content:
                    if block.type != "tool_use":
                        continue
                    result = await _execute_tool(block.name, block.input)
                    tool_results.append({
                        "type": "tool_result",
                        "tool_use_id": block.id,
                        "content": result,
                    })
                    yield _sse({
                        "type": "tool_result",
                        "id": block.id,
                        "tool": block.name,
                        "output": result[:1000],  # preview in SSE
                    })
                messages.append({"role": "user", "content": tool_results})
            else:
                yield _sse({"type": "done", "stop_reason": response.stop_reason})
                break

    except anthropic.APIError:
        logger.exception("Anthropic API error in agent loop for session %s", session_id)
        yield _sse({"type": "error", "message": "Upstream API error"})
    except Exception:
        logger.exception("Unexpected error in agent loop for session %s", session_id)
        yield _sse({"type": "error", "message": "Internal server error"})
    finally:
        session["status"] = "idle"


# ---------------------------------------------------------------------------
# Session CRUD
# ---------------------------------------------------------------------------


@app.post("/v1/sessions", response_model=SessionOut, status_code=201, dependencies=[Depends(_require_auth)])
async def create_session():
    """Create a new conversation session."""
    sid = str(uuid.uuid4())
    now = time.time()
    _sessions[sid] = {"messages": [], "created_at": now, "status": "idle"}
    logger.info("Session created: %s", sid)
    return SessionOut(id=sid, status="idle", created_at=now, message_count=0)


@app.get("/v1/sessions", dependencies=[Depends(_require_auth)])
async def list_sessions():
    """List all in-memory sessions."""
    return [
        {
            "id": sid,
            "status": s["status"],
            "created_at": s["created_at"],
            "message_count": len(s["messages"]),
        }
        for sid, s in _sessions.items()
    ]


@app.get("/v1/sessions/{session_id}", response_model=SessionOut, dependencies=[Depends(_require_auth)])
async def get_session(session_id: str = PathParam(..., pattern=SESSION_ID_PATTERN)):
    """Get session metadata."""
    s = _sessions.get(session_id)
    if s is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return SessionOut(
        id=session_id,
        status=s["status"],
        created_at=s["created_at"],
        message_count=len(s["messages"]),
    )


@app.delete("/v1/sessions/{session_id}", status_code=204, dependencies=[Depends(_require_auth)])
async def delete_session(session_id: str = PathParam(..., pattern=SESSION_ID_PATTERN)):
    """Delete a session and its history."""
    if session_id not in _sessions:
        raise HTTPException(status_code=404, detail="Session not found")
    del _sessions[session_id]


# ---------------------------------------------------------------------------
# Message endpoints
# ---------------------------------------------------------------------------


@app.post("/v1/sessions/{session_id}/messages", response_model=MessageOut, dependencies=[Depends(_require_auth)])
async def send_message(
    req: MessageRequest,
    session_id: str = PathParam(..., pattern=SESSION_ID_PATTERN),
):
    """Send a message and block until done. Returns accumulated text."""
    full_text = ""
    async for chunk in _run_agent_stream(session_id, req.content):
        if chunk.startswith("data: "):
            try:
                event = json.loads(chunk[6:])
                if event.get("type") == "text":
                    full_text += event["text"]
                elif event.get("type") == "error":
                    raise HTTPException(status_code=500, detail=event["message"])
            except json.JSONDecodeError:
                pass
    return MessageOut(content=full_text)


@app.post("/v1/sessions/{session_id}/messages/stream", dependencies=[Depends(_require_auth)])
async def stream_message(
    req: MessageRequest,
    session_id: str = PathParam(..., pattern=SESSION_ID_PATTERN),
):
    """
    Send a message and stream the response as Server-Sent Events.

    SSE event shapes:
        {"type": "text",        "text": "..."}
        {"type": "tool_use",    "id": "...", "tool": "bash", "input": {...}}
        {"type": "tool_result", "id": "...", "tool": "bash", "output": "..."}
        {"type": "done",        "stop_reason": "end_turn"}
        {"type": "error",       "message": "..."}
    """
    if session_id not in _sessions:
        raise HTTPException(status_code=404, detail="Session not found")
    return StreamingResponse(
        _run_agent_stream(session_id, req.content),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Health & info
# ---------------------------------------------------------------------------


@app.get("/v1/health")
def health():
    return {"status": "ok", "initialized": _client is not None}


@app.get("/v1/info")
def info():
    return {"name": "Claude Code Server", "version": "2.0.0", "model": MODEL}


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "server:app",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8000")),
        reload=os.environ.get("RELOAD", "false").lower() == "true",
        log_level="info",
    )
