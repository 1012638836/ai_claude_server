"use client";

import { useState, useRef, useEffect, useCallback } from "react";
import type { Session, DisplayMsg, SSEEvent, HistoryMsg } from "./types";
import Header from "./components/Header";
import Sidebar from "./components/Sidebar";
import ChatArea from "./components/ChatArea";

export default function Home() {
  const [server, setServer] = useState("http://localhost:8971");
  const [apiKey, setApiKey] = useState("");
  const [connected, setConnected] = useState<"idle" | "ok" | "err" | "checking">("idle");
  const [sessions, setSessions] = useState<Session[]>([]);
  const [currentSessionId, setCurrentSessionId] = useState<string | null>(null);
  const [isStreaming, setIsStreaming] = useState(false);
  const [messageMap, setMessageMap] = useState<Record<string, DisplayMsg[]>>({});

  const currentMessages = currentSessionId ? (messageMap[currentSessionId] ?? []) : [];

  function headers() {
    return { "Content-Type": "application/json", Authorization: `Bearer ${apiKey}` };
  }

  async function checkHealth() {
    setConnected("checking");
    try {
      const r = await fetch(`${server}/v1/health`);
      if (!r.ok) throw new Error(String(r.status));
      setConnected("ok");
      await refreshSessions();
    } catch {
      setConnected("err");
    }
  }

  const refreshSessions = useCallback(async () => {
    try {
      const r = await fetch(`${server}/v1/sessions`, {
        headers: { Authorization: `Bearer ${apiKey}` },
      });
      if (!r.ok) return;
      const list: Session[] = await r.json();
      setSessions(list);
    } catch {}
  }, [server, apiKey]);

  async function newSession() {
    try {
      const r = await fetch(`${server}/v1/sessions`, {
        method: "POST",
        headers: headers(),
        body: JSON.stringify({}),
      });
      if (!r.ok) return;
      const s: Session = await r.json();
      setSessions((prev) => [...prev, s]);
      setCurrentSessionId(s.id);
      setMessageMap((prev) => ({ ...prev, [s.id]: [] }));
    } catch {}
  }

  async function deleteSession(id: string) {
    if (!confirm(`确认删除 session ${id.slice(0, 8)}…?`)) return;
    try {
      await fetch(`${server}/v1/sessions/${id}`, { method: "DELETE", headers: headers() });
      setSessions((prev) => prev.filter((s) => s.id !== id));
      setMessageMap((prev) => { const next = { ...prev }; delete next[id]; return next; });
      if (currentSessionId === id) setCurrentSessionId(null);
    } catch {}
  }

  async function selectSession(id: string) {
    setIsStreaming(false);
    setCurrentSessionId(id);
    if (messageMap[id] !== undefined) return;
    try {
      const r = await fetch(`${server}/v1/sessions/${id}/history`, {
        headers: { Authorization: `Bearer ${apiKey}` },
      });
      if (!r.ok) { setMessageMap((prev) => ({ ...prev, [id]: [] })); return; }
      const history: HistoryMsg[] = await r.json();
      const msgs: DisplayMsg[] = history.map((h) => ({
        id: crypto.randomUUID(),
        role: h.role,
        text: h.content,
        blocks: h.total_cost_usd
          ? [{ kind: "cost" as const, cost_usd: h.total_cost_usd, num_turns: h.num_turns ?? 0 }]
          : [],
      }));
      setMessageMap((prev) => ({ ...prev, [id]: msgs }));
    } catch {
      setMessageMap((prev) => ({ ...prev, [id]: [] }));
    }
  }

  function patchAssistant(sessionId: string, msgId: string, fn: (m: DisplayMsg) => DisplayMsg) {
    setMessageMap((prev) => ({
      ...prev,
      [sessionId]: (prev[sessionId] ?? []).map((m) => (m.id === msgId ? fn(m) : m)),
    }));
  }

  function handleEvent(sessionId: string, assistantId: string, ev: SSEEvent) {
    patchAssistant(sessionId, assistantId, (m) => {
      switch (ev.type) {
        case "text":        return { ...m, text: m.text + ev.text };
        case "thinking":    return { ...m, blocks: [...m.blocks, { kind: "thinking", text: ev.text }] };
        case "tool_use":    return { ...m, blocks: [...m.blocks, { kind: "tool_use", id: ev.id, tool: ev.tool, input: ev.input }] };
        case "tool_result": return { ...m, blocks: [...m.blocks, { kind: "tool_result", tool_use_id: ev.tool_use_id, is_error: ev.is_error, output: ev.output }] };
        case "done":        return ev.total_cost_usd ? { ...m, blocks: [...m.blocks, { kind: "cost", cost_usd: ev.total_cost_usd, num_turns: ev.num_turns }] } : m;
        case "error":       return { ...m, text: m.text + `\n❌ ${ev.message}` };
        default:            return m;
      }
    });
  }

  async function sendMessage(prompt: string) {
    if (!currentSessionId || isStreaming || !prompt.trim()) return;
    const sid = currentSessionId;
    const userMsg: DisplayMsg = { id: crypto.randomUUID(), role: "user", text: prompt, blocks: [] };
    const assistantId = crypto.randomUUID();
    const assistantMsg: DisplayMsg = { id: assistantId, role: "assistant", text: "", blocks: [], streaming: true };

    setMessageMap((prev) => ({
      ...prev,
      [sid]: [...(prev[sid] ?? []), userMsg, assistantMsg],
    }));
    setIsStreaming(true);

    try {
      const resp = await fetch(`${server}/v1/sessions/${sid}/messages/stream`, {
        method: "POST",
        headers: headers(),
        body: JSON.stringify({ content: prompt }),
      });
      if (!resp.ok) {
        const txt = await resp.text();
        patchAssistant(sid, assistantId, (m) => ({ ...m, text: `❌ ${resp.status}: ${txt}`, streaming: false }));
        return;
      }
      const reader = resp.body!.getReader();
      const dec = new TextDecoder();
      let buf = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += dec.decode(value, { stream: true });
        const lines = buf.split("\n");
        buf = lines.pop() ?? "";
        for (const line of lines) {
          if (!line.startsWith("data: ")) continue;
          try { handleEvent(sid, assistantId, JSON.parse(line.slice(6))); } catch {}
        }
      }
    } catch (e: unknown) {
      const msg = e instanceof Error ? e.message : String(e);
      patchAssistant(sid, assistantId, (m) => ({ ...m, text: `❌ 网络错误: ${msg}`, streaming: false }));
    } finally {
      patchAssistant(sid, assistantId, (m) => ({ ...m, streaming: false }));
      setIsStreaming(false);
      refreshSessions();
    }
  }

  useEffect(() => {
    if (!isStreaming) return;
    const t = setInterval(refreshSessions, 3000);
    return () => clearInterval(t);
  }, [isStreaming, refreshSessions]);

  return (
    <div style={{ display: "flex", flexDirection: "column", height: "100vh" }}>
      <Header
        server={server} setServer={setServer}
        apiKey={apiKey} setApiKey={setApiKey}
        connected={connected} onConnect={checkHealth}
      />
      <div style={{ display: "flex", flex: 1, overflow: "hidden" }}>
        <Sidebar
          sessions={sessions}
          currentSessionId={currentSessionId}
          onNew={newSession}
          onSelect={selectSession}
          onDelete={deleteSession}
          onRefresh={refreshSessions}
        />
        <ChatArea
          sessionId={currentSessionId}
          messages={currentMessages}
          isStreaming={isStreaming}
          onSend={sendMessage}
        />
      </div>
    </div>
  );
}
