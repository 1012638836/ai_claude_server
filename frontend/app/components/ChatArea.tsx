"use client";

import { useEffect, useRef, useState, KeyboardEvent } from "react";
import type { DisplayMsg } from "../types";
import BlockRenderer from "./BlockRenderer";

interface Props {
  sessionId: string | null;
  messages: DisplayMsg[];
  isStreaming: boolean;
  onSend: (prompt: string) => void;
}

export default function ChatArea({ sessionId, messages, isStreaming, onSend }: Props) {
  const [prompt, setPrompt] = useState("");
  const bottomRef = useRef<HTMLDivElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  function handleKey(e: KeyboardEvent<HTMLTextAreaElement>) {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submit();
    }
  }

  function submit() {
    if (!prompt.trim() || isStreaming || !sessionId) return;
    onSend(prompt.trim());
    setPrompt("");
    if (textareaRef.current) textareaRef.current.style.height = "auto";
  }

  function autoResize(e: React.ChangeEvent<HTMLTextAreaElement>) {
    setPrompt(e.target.value);
    e.target.style.height = "auto";
    e.target.style.height = Math.min(e.target.scrollHeight, 160) + "px";
  }

  const canSend = !!sessionId && !isStreaming;

  return (
    <div style={{ flex: 1, display: "flex", flexDirection: "column", overflow: "hidden" }}>
      {/* Toolbar */}
      <div style={{
        padding: "8px 16px",
        borderBottom: "1px solid var(--border)",
        background: "var(--surface)",
        display: "flex",
        alignItems: "center",
        gap: 10,
        fontSize: 12,
        color: "var(--muted)",
        flexShrink: 0,
      }}>
        {sessionId ? (
          <>
            <span>Session:</span>
            <span style={{ fontFamily: "var(--mono)", fontSize: 11, color: "var(--accent)" }}>{sessionId}</span>
            <span style={{ marginLeft: "auto", fontSize: 11 }}>流式输出 · SSE</span>
          </>
        ) : (
          <span>未选择 Session</span>
        )}
      </div>

      {/* Messages */}
      <div style={{ flex: 1, overflowY: "auto", padding: 16, display: "flex", flexDirection: "column", gap: 12 }}>
        {messages.length === 0 ? (
          <div style={{
            flex: 1, display: "flex", flexDirection: "column",
            alignItems: "center", justifyContent: "center",
            gap: 12, color: "var(--muted)", textAlign: "center", padding: 40,
            minHeight: 300,
          }}>
            <div style={{ fontSize: 48 }}>{sessionId ? "💬" : "🤖"}</div>
            <h2 style={{ fontSize: 18, color: "var(--text)" }}>
              {sessionId ? "Session 就绪" : "Claude Code Server Demo"}
            </h2>
            <p style={{ fontSize: 13, maxWidth: 320, lineHeight: 1.6 }}>
              {sessionId
                ? "在下方输入消息开始对话。支持多轮对话，工具调用和思考过程会实时展示。"
                : "输入服务器地址和 API Key，点击连接，新建 Session 后即可开始对话。"}
            </p>
          </div>
        ) : (
          messages.map((msg) => <MessageBubble key={msg.id} msg={msg} />)
        )}
        <div ref={bottomRef} />
      </div>

      {/* Input */}
      <div style={{
        padding: "12px 16px",
        background: "var(--surface)",
        borderTop: "1px solid var(--border)",
        display: "flex",
        gap: 10,
        alignItems: "flex-end",
        flexShrink: 0,
      }}>
        <textarea
          ref={textareaRef}
          value={prompt}
          onChange={autoResize}
          onKeyDown={handleKey}
          placeholder="输入消息… (Shift+Enter 换行，Enter 发送)"
          rows={1}
          disabled={!canSend}
          style={{
            flex: 1,
            background: "var(--surface2)",
            border: "1px solid var(--border)",
            borderRadius: 8,
            color: "var(--text)",
            fontFamily: "inherit",
            fontSize: 14,
            padding: "10px 14px",
            outline: "none",
            resize: "none",
            minHeight: 44,
            maxHeight: 160,
            lineHeight: 1.5,
            opacity: canSend ? 1 : 0.5,
          }}
        />
        <button
          onClick={submit}
          disabled={!canSend}
          style={{
            height: 44,
            padding: "0 18px",
            background: canSend ? "var(--accent)" : "#3a3a5c",
            color: canSend ? "#fff" : "var(--muted)",
            border: "none",
            borderRadius: 8,
            fontSize: 14,
            fontWeight: 600,
            cursor: canSend ? "pointer" : "not-allowed",
            whiteSpace: "nowrap",
          }}
        >
          {isStreaming ? "…" : "发送"}
        </button>
      </div>
    </div>
  );
}

function MessageBubble({ msg }: { msg: DisplayMsg }) {
  const isUser = msg.role === "user";
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
      <div style={{
        fontSize: 10,
        fontWeight: 700,
        textTransform: "uppercase",
        letterSpacing: ".8px",
        color: isUser ? "var(--accent2)" : "var(--accent)",
      }}>
        {isUser ? "You" : "Claude"}
      </div>
      <div style={{
        background: isUser ? "var(--surface2)" : "var(--surface)",
        border: isUser ? "1px solid var(--accent)" : "1px solid var(--border)",
        borderLeft: isUser ? "3px solid var(--accent2)" : undefined,
        borderRadius: 10,
        padding: "10px 14px",
        fontSize: 14,
        lineHeight: 1.65,
        whiteSpace: "pre-wrap",
        wordBreak: "break-word",
      }}>
        {msg.text}
        {msg.streaming && <span className="cursor-blink" />}
      </div>
      {msg.blocks.length > 0 && (
        <div style={{ display: "flex", flexDirection: "column", gap: 6, marginTop: 4 }}>
          {msg.blocks.map((b, i) => <BlockRenderer key={i} block={b} />)}
        </div>
      )}
    </div>
  );
}
