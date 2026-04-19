"""
Claude Code Server — wraps the local `claude` CLI via claude-agent-sdk.

Every message drives an actual Claude Code process, giving access to all
configured tools, skills (/professor-extractor, etc.), MCP servers, and hooks.
Conversations are resumed across turns via the session_id returned by the SDK.

Usage:
    SERVER_API_KEY=secret  uvicorn server:app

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

import json
import logging
import os
import sys
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncIterator

# ANTHROPIC_API_KEY 若存在会覆盖 settings.json 里的 ANTHROPIC_AUTH_TOKEN 导致 429
os.environ.pop("ANTHROPIC_API_KEY", None)

from claude_agent_sdk import query
from claude_agent_sdk.types import (
    AssistantMessage,
    ClaudeAgentOptions,
    ResultMessage,
    TextBlock,
    ThinkingBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)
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

SESSION_ID_PATTERN = r"^[a-zA-Z0-9_\-]{8,128}$"
MAX_MSG_LEN = 100_000
DEFAULT_CWD = os.environ.get("CLAUDE_CWD", os.getcwd())
PERMISSION_MODE = os.environ.get("CLAUDE_PERMISSION_MODE", "bypassPermissions")
PERSIST_FILE = os.environ.get("SESSIONS_FILE", os.path.join(os.path.dirname(__file__), "sessions.json"))

# ---------------------------------------------------------------------------
# Global state: our session_id → session metadata
# ---------------------------------------------------------------------------

_sessions: dict[str, dict] = {}
# {
#   "status": "idle" | "running",
#   "created_at": float,
#   "cwd": str,
#   "claude_session_id": str | None,   ← returned by SDK, used to resume
#   "message_count": int,
#   "history": list[dict],             ← [{role, content, timestamp, ...}]
# }


def _load_sessions() -> None:
    """Load sessions from disk on startup."""
    if not os.path.exists(PERSIST_FILE):
        return
    try:
        with open(PERSIST_FILE, "r", encoding="utf-8") as f:
            data: dict = json.load(f)
        for sid, s in data.items():
            s["status"] = "idle"  # reset running state after restart
            s.setdefault("history", [])
            _sessions[sid] = s
        logger.info("Loaded %d sessions from %s", len(_sessions), PERSIST_FILE)
    except Exception:
        logger.exception("Failed to load sessions from %s", PERSIST_FILE)


def _save_sessions() -> None:
    """Persist sessions to disk (fire-and-forget, errors are logged)."""
    try:
        with open(PERSIST_FILE, "w", encoding="utf-8") as f:
            json.dump(_sessions, f, ensure_ascii=False, indent=2)
    except Exception:
        logger.exception("Failed to save sessions to %s", PERSIST_FILE)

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
    _load_sessions()
    try:
        from claude_agent_sdk._cli_version import get_cli_version
        ver = get_cli_version()
        logger.info("Claude Code Server ready (CLI version=%s, cwd=%s, permission=%s)", ver, DEFAULT_CWD, PERMISSION_MODE)
    except Exception:
        logger.info("Claude Code Server ready (cwd=%s, permission=%s)", DEFAULT_CWD, PERMISSION_MODE)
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
    description="HTTP REST API backed by the local Claude Code CLI",
    version="3.0.0",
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


class CreateSessionRequest(BaseModel):
    cwd: str | None = Field(default=None, description="Working directory for this session")
    permission_mode: str | None = Field(default=None, description="Override permission mode")


class MessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=MAX_MSG_LEN)


class SessionOut(BaseModel):
    id: str
    status: str
    created_at: float
    message_count: int
    cwd: str
    claude_session_id: str | None


class MessageOut(BaseModel):
    content: str
    session_id: str | None = None


# ---------------------------------------------------------------------------
# SSE helper
# ---------------------------------------------------------------------------


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


# ---------------------------------------------------------------------------
# Core: drive Claude Code CLI and stream back SSE events
# ---------------------------------------------------------------------------


async def _run_claude_stream(our_session_id: str, prompt: str) -> AsyncIterator[str]:
    """
    Drive the local `claude` CLI via claude-agent-sdk.
    If the session has a previous claude_session_id, resume it.
    Yields SSE-formatted strings.
    """
    session = _sessions.get(our_session_id)
    if session is None:
        yield _sse({"type": "error", "message": f"Session {our_session_id} not found"})
        return

    session["status"] = "running"
    session["message_count"] += 1

    # Persist user message
    session["history"].append({"role": "user", "content": prompt, "timestamp": time.time()})
    _save_sessions()

    cwd = session.get("cwd") or DEFAULT_CWD
    permission = session.get("permission_mode") or PERMISSION_MODE
    resume_id = session.get("claude_session_id")

    opts = ClaudeAgentOptions(
        permission_mode=permission,
        cwd=cwd,
    )
    if resume_id:
        opts.resume = resume_id

    logger.info(
        "[session:%s] prompt=%s... (resume=%s)",
        our_session_id[:8],
        prompt[:80],
        resume_id,
    )

    def _extract_tool_result_output(block: ToolResultBlock) -> str:
        content = block.content
        if isinstance(content, list):
            return "\n".join(
                c.get("text", "") if isinstance(c, dict) else str(c)
                for c in content
            )
        return str(content) if content else ""

    try:
        accumulated_text = ""
        async for message in query(prompt=prompt, options=opts):
            if isinstance(message, AssistantMessage):
                for block in message.content:
                    if isinstance(block, TextBlock):
                        accumulated_text += block.text
                        yield _sse({"type": "text", "text": block.text})

                    elif isinstance(block, ThinkingBlock):
                        yield _sse({"type": "thinking", "text": block.thinking})

                    elif isinstance(block, ToolUseBlock):
                        yield _sse({
                            "type": "tool_use",
                            "id": block.id,
                            "tool": block.name,
                            "input": block.input,
                        })

            elif isinstance(message, UserMessage):
                # Tool results arrive as ToolResultBlock inside UserMessage
                blocks = message.content if isinstance(message.content, list) else []
                for block in blocks:
                    if isinstance(block, ToolResultBlock):
                        yield _sse({
                            "type": "tool_result",
                            "tool_use_id": block.tool_use_id,
                            "is_error": bool(block.is_error),
                            "output": _extract_tool_result_output(block),
                        })

            elif isinstance(message, ResultMessage):
                # Save the claude session_id so the next turn can resume
                if message.session_id:
                    session["claude_session_id"] = message.session_id
                    logger.info(
                        "[session:%s] claude_session_id=%s",
                        our_session_id[:8],
                        message.session_id,
                    )
                # Persist assistant message
                session["history"].append({
                    "role": "assistant",
                    "content": accumulated_text,
                    "timestamp": time.time(),
                    "num_turns": message.num_turns,
                    "total_cost_usd": message.total_cost_usd,
                })
                _save_sessions()
                yield _sse({
                    "type": "done",
                    "is_error": message.is_error,
                    "result": message.result,
                    "num_turns": message.num_turns,
                    "total_cost_usd": message.total_cost_usd,
                    "claude_session_id": message.session_id,
                })

    except Exception:
        logger.exception("Error in claude stream for session %s", our_session_id)
        yield _sse({"type": "error", "message": "Internal error running Claude Code"})
    finally:
        session["status"] = "idle"


# ---------------------------------------------------------------------------
# Session CRUD
# ---------------------------------------------------------------------------


@app.post("/v1/sessions", response_model=SessionOut, status_code=201, dependencies=[Depends(_require_auth)])
async def create_session(req: CreateSessionRequest = CreateSessionRequest()):
    """
    Create a new session.  Optionally specify a working directory and permission mode.
    The session maintains conversation history across turns by storing the
    claude_session_id returned by the SDK.
    """
    sid = str(uuid.uuid4())
    now = time.time()
    cwd = req.cwd or DEFAULT_CWD
    _sessions[sid] = {
        "status": "idle",
        "created_at": now,
        "cwd": cwd,
        "permission_mode": req.permission_mode,
        "claude_session_id": None,
        "message_count": 0,
        "history": [],
    }
    logger.info("Session created: %s (cwd=%s)", sid, cwd)
    _save_sessions()
    return SessionOut(
        id=sid,
        status="idle",
        created_at=now,
        message_count=0,
        cwd=cwd,
        claude_session_id=None,
    )


@app.get("/v1/sessions", dependencies=[Depends(_require_auth)])
async def list_sessions():
    """List all in-memory sessions."""
    return [
        {
            "id": sid,
            "status": s["status"],
            "created_at": s["created_at"],
            "message_count": s["message_count"],
            "cwd": s["cwd"],
            "claude_session_id": s.get("claude_session_id"),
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
        message_count=s["message_count"],
        cwd=s["cwd"],
        claude_session_id=s.get("claude_session_id"),
    )


@app.delete("/v1/sessions/{session_id}", status_code=204, dependencies=[Depends(_require_auth)])
async def delete_session(session_id: str = PathParam(..., pattern=SESSION_ID_PATTERN)):
    """Delete a session and its history."""
    if session_id not in _sessions:
        raise HTTPException(status_code=404, detail="Session not found")
    del _sessions[session_id]
    _save_sessions()


@app.get("/v1/sessions/{session_id}/history", dependencies=[Depends(_require_auth)])
async def get_history(session_id: str = PathParam(..., pattern=SESSION_ID_PATTERN)):
    """Return the persisted message history for a session."""
    s = _sessions.get(session_id)
    if s is None:
        raise HTTPException(status_code=404, detail="Session not found")
    return s.get("history", [])


@app.post("/v1/sessions/{session_id}/messages", response_model=MessageOut, dependencies=[Depends(_require_auth)])
async def send_message(
    req: MessageRequest,
    session_id: str = PathParam(..., pattern=SESSION_ID_PATTERN),
):
    """
    Send a message and block until the Claude Code process finishes.
    Returns the accumulated text response.
    """
    if session_id not in _sessions:
        raise HTTPException(status_code=404, detail="Session not found")

    full_text = ""
    claude_session_id = None
    async for chunk in _run_claude_stream(session_id, req.content):
        if chunk.startswith("data: "):
            try:
                event = json.loads(chunk[6:])
                if event.get("type") == "text":
                    full_text += event["text"]
                elif event.get("type") == "done":
                    claude_session_id = event.get("claude_session_id")
                elif event.get("type") == "error":
                    raise HTTPException(status_code=500, detail=event["message"])
            except (json.JSONDecodeError, KeyError):
                pass
    return MessageOut(content=full_text, session_id=claude_session_id)


@app.post("/v1/sessions/{session_id}/messages/stream", dependencies=[Depends(_require_auth)])
async def stream_message(
    req: MessageRequest,
    session_id: str = PathParam(..., pattern=SESSION_ID_PATTERN),
):
    """
    Send a message and stream the response as Server-Sent Events.

    SSE event shapes:
        {"type": "text",        "text": "..."}
        {"type": "thinking",    "text": "..."}
        {"type": "tool_use",    "id": "...", "tool": "bash", "input": {...}}
        {"type": "tool_result", "tool_use_id": "...", "is_error": false, "output": "..."}
        {"type": "done",        "is_error": false, "result": "...", "num_turns": 3,
                                "total_cost_usd": 0.012, "claude_session_id": "..."}
        {"type": "error",       "message": "..."}
    """
    if session_id not in _sessions:
        raise HTTPException(status_code=404, detail="Session not found")
    return StreamingResponse(
        _run_claude_stream(session_id, req.content),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ---------------------------------------------------------------------------
# Health & info
# ---------------------------------------------------------------------------


@app.get("/v1/health")
def health():
    return {
        "status": "ok",
        "sessions": len(_sessions),
        "default_cwd": DEFAULT_CWD,
        "permission_mode": PERMISSION_MODE,
    }


@app.get("/v1/info")
def info():
    return {
        "name": "Claude Code Server",
        "version": "3.0.0",
        "backend": "claude-agent-sdk (local Claude Code CLI)",
        "default_cwd": DEFAULT_CWD,
    }


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    import uvicorn

    uvicorn.run(
        "server:app",
        host=os.environ.get("HOST", "0.0.0.0"),
        port=int(os.environ.get("PORT", "8971")),
        reload=os.environ.get("RELOAD", "false").lower() == "true",
        log_level="info",
    )
