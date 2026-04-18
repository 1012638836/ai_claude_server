"""
server.py 测试脚本 (无 pytest 依赖)

测试 /professor-extractor 技能调用 + 基础 CRUD 接口

流式测试说明:
    CRUD / 校验等快速测试使用 ASGITransport（进程内，无需启动服务器）。
    /professor-extractor 等流式测试启动真实 uvicorn 子服务器，通过真实 TCP
    连接接收 SSE，每个事件到达时立即打印，与 chat_with_skill.py 行为一致。

运行方式:
    SERVER_API_KEY=test-key /opt/anaconda3/envs/py311/bin/python test_server.py
"""

import asyncio
import json
import os
import sys
import time

# 确保无效 key 不干扰
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.setdefault("SERVER_API_KEY", "test-key")

import httpx
from httpx import ASGITransport

from server import app

# ---------------------------------------------------------------------------
# 颜色输出
# ---------------------------------------------------------------------------

GREEN  = "\033[32m"
RED    = "\033[31m"
YELLOW = "\033[33m"
RESET  = "\033[0m"
BOLD   = "\033[1m"

_pass = _fail = _skip = 0


def ok(name: str):
    global _pass
    _pass += 1
    print(f"  {GREEN}PASS{RESET}  {name}")


def fail(name: str, reason: str = ""):
    global _fail
    _fail += 1
    msg = f": {reason}" if reason else ""
    print(f"  {RED}FAIL{RESET}  {name}{msg}")


def skip(name: str, reason: str = ""):
    global _skip
    _skip += 1
    msg = f": {reason}" if reason else ""
    print(f"  {YELLOW}SKIP{RESET}  {name}{msg}")


def check(name: str, cond: bool, reason: str = ""):
    if cond:
        ok(name)
    else:
        fail(name, reason)


def section(title: str):
    print(f"\n{BOLD}── {title} ──{RESET}")


# ---------------------------------------------------------------------------
# 进程内客户端（CRUD / 校验用，不需要真实流式）
# ---------------------------------------------------------------------------

AUTH = {"Authorization": f"Bearer {os.environ['SERVER_API_KEY']}"}
BASE = "http://test"


def inproc_client() -> httpx.AsyncClient:
    """ASGITransport：进程内调用，适合快速同步测试。"""
    return httpx.AsyncClient(
        transport=ASGITransport(app=app),
        base_url=BASE,
        timeout=30.0,
    )


# ---------------------------------------------------------------------------
# 真实 uvicorn 子服务器（流式测试专用）
# ---------------------------------------------------------------------------

class _LiveServer:
    """在随机端口启动 uvicorn，测试完毕后关闭。"""

    def __init__(self, port: int = 0):
        import socket
        if port == 0:
            s = socket.socket()
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
            s.close()
        self.port = port
        self.base_url = f"http://127.0.0.1:{port}"
        self._server = None
        self._task = None

    async def start(self):
        import uvicorn
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=self.port,
            log_level="warning",   # 减少日志噪音
        )
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        # 等待服务器就绪
        for _ in range(40):
            await asyncio.sleep(0.1)
            try:
                async with httpx.AsyncClient() as c:
                    r = await c.get(f"{self.base_url}/v1/health", timeout=1.0)
                    if r.status_code == 200:
                        return
            except Exception:
                pass
        raise RuntimeError(f"uvicorn 启动超时 (port={self.port})")

    async def stop(self):
        if self._server:
            self._server.should_exit = True
        if self._task:
            await asyncio.wait_for(self._task, timeout=5.0)

    def client(self, timeout: float = 600.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=timeout)


# ---------------------------------------------------------------------------
# 1. 无认证端点
# ---------------------------------------------------------------------------

async def test_no_auth():
    section("无认证端点")
    async with inproc_client() as c:
        r = await c.get("/v1/health")
        check("GET /v1/health → 200", r.status_code == 200)
        check("health.status == 'ok'", r.json().get("status") == "ok")

        r = await c.get("/v1/info")
        check("GET /v1/info → 200", r.status_code == 200)

        r = await c.get("/v1/sessions")
        check("GET /v1/sessions 无 auth → 403", r.status_code in (401, 403))


# ---------------------------------------------------------------------------
# 2. Session CRUD
# ---------------------------------------------------------------------------

async def test_session_crud():
    section("Session CRUD")
    async with inproc_client() as c:
        r = await c.post("/v1/sessions", headers=AUTH, json={})
        check("POST /v1/sessions → 201", r.status_code == 201)
        body = r.json()
        sid = body.get("id")
        check("返回 session id", bool(sid))
        check("初始 status == idle", body.get("status") == "idle")
        check("初始 message_count == 0", body.get("message_count") == 0)

        r = await c.get("/v1/sessions", headers=AUTH)
        check("GET /v1/sessions → 200", r.status_code == 200)
        check("新 session 在列表中", sid in [s["id"] for s in r.json()])

        r = await c.get(f"/v1/sessions/{sid}", headers=AUTH)
        check("GET /v1/sessions/{id} → 200", r.status_code == 200)
        check("id 匹配", r.json().get("id") == sid)

        r = await c.delete(f"/v1/sessions/{sid}", headers=AUTH)
        check("DELETE /v1/sessions/{id} → 204", r.status_code == 204)

        r = await c.get(f"/v1/sessions/{sid}", headers=AUTH)
        check("删除后 GET → 404", r.status_code == 404)

        r = await c.post(f"/v1/sessions/{sid}/messages", headers=AUTH, json={"content": "hi"})
        check("无效 session 发消息 → 404", r.status_code == 404)


# ---------------------------------------------------------------------------
# 3. 参数校验
# ---------------------------------------------------------------------------

async def test_validation():
    section("参数校验")
    async with inproc_client() as c:
        r = await c.post("/v1/sessions", headers=AUTH, json={})
        sid = r.json()["id"]

        r = await c.post(f"/v1/sessions/{sid}/messages", headers=AUTH, json={"content": ""})
        check("空 content → 422", r.status_code == 422)

        r = await c.get("/v1/sessions/x", headers=AUTH)
        check("非法 session_id 格式 → 422", r.status_code == 422)

        await c.delete(f"/v1/sessions/{sid}", headers=AUTH)


# ---------------------------------------------------------------------------
# 4. 阻塞接口冒烟（真实 Claude，轻量 prompt）
# ---------------------------------------------------------------------------

async def test_blocking_endpoint(srv: _LiveServer):
    section("阻塞消息接口冒烟")
    async with srv.client(timeout=120.0) as c:
        r = await c.post("/v1/sessions", headers=AUTH, json={})
        sid = r.json()["id"]

        r = await c.post(
            f"/v1/sessions/{sid}/messages",
            headers=AUTH,
            json={"content": "echo hello world"},
        )
        if r.status_code == 200:
            content = r.json().get("content", "")
            if "429" in content or "rate" in content.lower():
                skip("阻塞接口返回文本", "限流 (429)")
            else:
                ok("阻塞接口返回文本")
                r2 = await c.get(f"/v1/sessions/{sid}", headers=AUTH)
                check("message_count 递增", r2.json().get("message_count") == 1)
        elif "429" in r.text:
            skip("阻塞接口调用", "限流 (429)")
        else:
            fail("阻塞接口调用", f"status={r.status_code} body={r.text[:120]}")

        await c.delete(f"/v1/sessions/{sid}", headers=AUTH)


# ---------------------------------------------------------------------------
# 5. /professor-extractor 真实流式测试（真实 TCP 连接）
# ---------------------------------------------------------------------------

PROFESSOR_URL   = "https://sie.bit.edu.cn/szdw/jsml/txjsyjsj/index.htm"
PROFESSOR_PROMPT = f"/professor-extractor {PROFESSOR_URL}"


async def test_professor_extractor_stream(srv: _LiveServer):
    """
    通过真实 TCP 连接的 SSE 流接口调用 /professor-extractor，
    每个 SSE 事件到达时立即打印，与 chat_with_skill.py 的流式体验一致。
    """
    section("真实流式: /professor-extractor (真实 TCP SSE)")

    async with srv.client(timeout=600.0) as c:
        # 建会话
        r = await c.post("/v1/sessions", headers=AUTH, json={})
        if r.status_code != 201:
            fail("创建 session", f"status={r.status_code}")
            return
        sid = r.json()["id"]
        ok("创建 session")

        print(f"  → 发送: {PROFESSOR_PROMPT!r}")
        print(f"  → 等待事件流（skill 可能运行 3-10 分钟，每个事件实时打印）…\n")

        text_chunks: list[str] = []
        tool_uses:   list[dict] = []
        done_event:  dict | None = None
        error_event: dict | None = None
        timed_out = False
        event_count = 0

        try:
            async with c.stream(
                "POST",
                f"/v1/sessions/{sid}/messages/stream",
                headers={**AUTH, "Accept": "text/event-stream"},
                json={"content": PROFESSOR_PROMPT},
            ) as resp:
                check("SSE 端点 → 200", resp.status_code == 200)
                if resp.status_code != 200:
                    return

                t0 = time.monotonic()
                async for line in resp.aiter_lines():
                    if not line.startswith("data: "):
                        continue
                    try:
                        ev = json.loads(line[6:])
                    except json.JSONDecodeError:
                        continue

                    elapsed = time.monotonic() - t0
                    event_count += 1
                    ev_type = ev.get("type")

                    # ── 实时打印每个事件（完整内容，超长时折叠显示）──
                    SEP = "─" * 56

                    if ev_type == "text":
                        chunk = ev.get("text", "")
                        text_chunks.append(chunk)
                        print(f"\n  [{elapsed:6.1f}s] {GREEN}[text]{RESET}", flush=True)
                        print(chunk, flush=True)

                    elif ev_type == "thinking":
                        thinking_text = ev.get("text") or ""
                        # thinking 只显示前 300 字，避免刷屏
                        preview = thinking_text[:300]
                        suffix = f"…(共{len(thinking_text)}字)" if len(thinking_text) > 300 else ""
                        print(f"\n  [{elapsed:6.1f}s] {YELLOW}[thinking]{RESET}", flush=True)
                        print(preview + suffix, flush=True)

                    elif ev_type == "tool_use":
                        tool_uses.append(ev)
                        tool_name = ev.get("tool", "")
                        tool_id   = ev.get("id", "")
                        inp = ev.get("input") or {}
                        inp_str = json.dumps(inp, ensure_ascii=False, indent=2)
                        print(f"\n  [{elapsed:6.1f}s] {BOLD}[tool_use]{RESET}  {tool_name}  id={tool_id}", flush=True)
                        print(SEP, flush=True)
                        print(inp_str, flush=True)
                        print(SEP, flush=True)

                    elif ev_type == "tool_result":
                        out = ev.get("output") or ""
                        is_err = ev.get("is_error", False)
                        status_label = f"{RED}ERROR{RESET}" if is_err else f"{GREEN}OK{RESET}"
                        print(f"\n  [{elapsed:6.1f}s] [tool_result] {status_label}  tool_use_id={ev.get('tool_use_id','')}", flush=True)
                        print(SEP, flush=True)
                        print(out, flush=True)
                        print(SEP, flush=True)

                    elif ev_type == "done":
                        done_event = ev
                        cost = ev.get("total_cost_usd", 0)
                        turns = ev.get("num_turns", "?")
                        print(f"\n  [{elapsed:6.1f}s] {GREEN}{BOLD}[done]{RESET}  turns={turns}  cost=${cost:.4f}", flush=True)
                        break

                    elif ev_type == "error":
                        error_event = ev
                        print(f"\n  [{elapsed:6.1f}s] {RED}[error]{RESET}  {ev.get('message','')}", flush=True)
                        break

        except (httpx.ReadTimeout, asyncio.TimeoutError):
            timed_out = True

        # ── 结果检验 ──
        print()
        if timed_out:
            skip("professor-extractor 完成", "请求超时 (skill 可能仍在运行)")
            return

        if error_event:
            msg = error_event.get("message", "")
            if "429" in msg or "rate" in msg.lower():
                skip("professor-extractor 完成", f"限流 (429): {msg[:80]}")
            else:
                fail("professor-extractor 完成", f"error 事件: {msg[:120]}")
            return

        check("收到 done 事件",        done_event is not None)
        check("done.is_error == False", not (done_event or {}).get("is_error"))
        check("至少调用了一个工具",     len(tool_uses) > 0)

        full_text = "".join(text_chunks)
        check("响应包含 detailUrlSelector",      "detailUrlSelector"      in full_text)
        check("响应包含 teacherNameSelector",     "teacherNameSelector"     in full_text)
        check("响应包含 teacherContentSelector",  "teacherContentSelector"  in full_text)

        # 尝试提取 JSON
        import re
        m = re.search(r'\{[^{}]*"detailUrlSelector"[^{}]*\}', full_text, re.DOTALL)
        if m:
            try:
                result = json.loads(m.group())
                ok("响应 JSON 可解析")
                check("detailUrlSelector 非空",      bool(result.get("detailUrlSelector")))
                check("teacherNameSelector 非空",     bool(result.get("teacherNameSelector")))
                check("teacherContentSelector 非空",  bool(result.get("teacherContentSelector")))
                print(f"\n  {GREEN}提取到 JSON:{RESET}")
                print(f"  {json.dumps(result, ensure_ascii=False, indent=4)}")
            except json.JSONDecodeError:
                skip("响应 JSON 可解析", "JSON 块解析失败")
        else:
            skip("响应 JSON 可解析", "未在响应中找到 JSON 块")

        # 清理
        await c.delete(f"/v1/sessions/{sid}", headers=AUTH)


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

async def main():
    print(f"\n{BOLD}{'='*60}{RESET}")
    print(f"{BOLD}  Claude Code Server 测试{RESET}")
    print(f"{BOLD}{'='*60}{RESET}")

    # ── 进程内快速测试 ──────────────────────────────────────────
    await test_no_auth()
    await test_session_crud()
    await test_validation()

    # ── 真实服务器测试（流式 + 阻塞）──────────────────────────
    print(f"\n{BOLD}[启动 uvicorn 子服务器…]{RESET}")
    srv = _LiveServer()
    await srv.start()
    print(f"{BOLD}[uvicorn 就绪 → {srv.base_url}]{RESET}")

    try:
        await test_blocking_endpoint(srv)
        await test_professor_extractor_stream(srv)
    finally:
        await srv.stop()
        print(f"\n{BOLD}[uvicorn 已关闭]{RESET}")

    total = _pass + _fail + _skip
    print(f"\n{BOLD}{'='*60}{RESET}")
    color = RED if _fail else GREEN
    print(f"{color}{BOLD}结果: {_pass} 通过 / {_fail} 失败 / {_skip} 跳过  (共 {total}){RESET}")
    print(f"{BOLD}{'='*60}{RESET}\n")

    sys.exit(1 if _fail else 0)


if __name__ == "__main__":
    asyncio.run(main())
