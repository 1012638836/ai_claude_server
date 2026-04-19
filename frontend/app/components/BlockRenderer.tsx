"use client";

import { useState } from "react";
import type { Block } from "../types";

function ToolUseBlock({ tool, input }: { tool: string; input: Record<string, unknown> }) {
  const [open, setOpen] = useState(false);
  return (
    <div style={{ border: "1px solid var(--tool-border)", background: "var(--tool-bg)", borderRadius: 10, overflow: "hidden", fontSize: 12 }}>
      <div onClick={() => setOpen(!open)} style={{
        display: "flex", alignItems: "center", gap: 8,
        padding: "6px 12px", cursor: "pointer",
        background: "rgba(0,0,0,.15)", borderBottom: open ? "1px solid var(--tool-border)" : "none",
      }}>
        <span>🔧</span>
        <span style={{ fontFamily: "var(--mono)", fontWeight: 700, color: "#4ade80" }}>{tool}</span>
        <span style={{ marginLeft: "auto", color: "var(--muted)", fontSize: 10 }}>{open ? "▼ 收起" : "▶ 展开"}</span>
      </div>
      {open && (
        <div style={{ padding: "8px 12px" }}>
          <pre style={{ fontFamily: "var(--mono)", fontSize: 11, color: "#b0c4b0", whiteSpace: "pre-wrap", wordBreak: "break-all", maxHeight: 200, overflowY: "auto" }}>
            {JSON.stringify(input, null, 2)}
          </pre>
        </div>
      )}
    </div>
  );
}

function ToolResultBlock({ tool_use_id, is_error, output }: { tool_use_id: string; is_error: boolean; output: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div style={{ border: "1px solid var(--border)", background: "rgba(0,0,0,.2)", borderRadius: 6, fontSize: 11, overflow: "hidden" }}>
      <div onClick={() => setOpen(!open)} style={{
        padding: "4px 10px", display: "flex", alignItems: "center", gap: 6,
        cursor: "pointer", background: "rgba(0,0,0,.2)",
        borderBottom: open ? "1px solid var(--border)" : "none",
      }}>
        <span>{is_error ? "❌" : "✅"}</span>
        <span style={{ fontFamily: "var(--mono)", color: "var(--muted)" }}>
          {is_error ? "Tool Error" : "Tool Result"} …{tool_use_id.slice(-6)}
        </span>
        <span style={{ marginLeft: "auto", color: "var(--muted)", fontSize: 10 }}>{open ? "▼ 收起" : "▶ 展开"}</span>
      </div>
      {open && (
        <pre style={{ padding: "6px 10px", fontFamily: "var(--mono)", fontSize: 11, color: "#b0b8d4", whiteSpace: "pre-wrap", maxHeight: 150, overflowY: "auto" }}>
          {output || "(empty)"}
        </pre>
      )}
    </div>
  );
}

function ThinkBlock({ text }: { text: string }) {
  const [open, setOpen] = useState(false);
  return (
    <div style={{ border: "1px solid var(--think-border)", background: "var(--think-bg)", borderRadius: 10, fontSize: 12, overflow: "hidden" }}>
      <div onClick={() => setOpen(!open)} style={{
        padding: "5px 12px", display: "flex", alignItems: "center", gap: 6,
        cursor: "pointer", color: "#a0a8e0", fontWeight: 600,
        borderBottom: open ? "1px solid var(--think-border)" : "none",
      }}>
        <span>💭</span><span>Thinking…</span>
        <span style={{ marginLeft: "auto", fontSize: 10 }}>{open ? "▼ 收起" : "▶ 展开"}</span>
      </div>
      {open && (
        <div style={{ padding: "8px 12px", fontStyle: "italic", color: "#7a80b0", lineHeight: 1.6, whiteSpace: "pre-wrap", maxHeight: 180, overflowY: "auto" }}>
          {text}
        </div>
      )}
    </div>
  );
}

export default function BlockRenderer({ block }: { block: Block }) {
  if (block.kind === "tool_use")    return <ToolUseBlock tool={block.tool} input={block.input} />;
  if (block.kind === "tool_result") return <ToolResultBlock tool_use_id={block.tool_use_id} is_error={block.is_error} output={block.output} />;
  if (block.kind === "thinking")    return <ThinkBlock text={block.text} />;
  if (block.kind === "cost") return (
    <div style={{ fontSize: 10, color: "var(--muted)", textAlign: "right", padding: "2px 4px" }}>
      ${block.cost_usd.toFixed(4)} · {block.num_turns} turns
    </div>
  );
  return null;
}
