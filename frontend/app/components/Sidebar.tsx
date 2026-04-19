"use client";

import type { Session } from "../types";

interface Props {
  sessions: Session[];
  currentSessionId: string | null;
  onNew: () => void;
  onSelect: (id: string) => void;
  onDelete: (id: string) => void;
  onRefresh: () => void;
}

export default function Sidebar({ sessions, currentSessionId, onNew, onSelect, onDelete, onRefresh }: Props) {
  return (
    <aside style={{
      width: 240,
      flexShrink: 0,
      background: "var(--surface)",
      borderRight: "1px solid var(--border)",
      display: "flex",
      flexDirection: "column",
      overflow: "hidden",
    }}>
      <div style={{
        padding: "10px 14px",
        fontSize: 11,
        fontWeight: 700,
        color: "var(--muted)",
        textTransform: "uppercase",
        letterSpacing: ".8px",
        borderBottom: "1px solid var(--border)",
        display: "flex",
        alignItems: "center",
        justifyContent: "space-between",
      }}>
        Sessions
        <button onClick={onNew} style={btnSmStyle}>+ 新建</button>
      </div>

      <div style={{ flex: 1, overflowY: "auto", padding: 6 }}>
        {sessions.length === 0 ? (
          <div style={{ padding: 20, textAlign: "center", color: "var(--muted)", fontSize: 12 }}>
            连接服务器后创建 Session
          </div>
        ) : sessions.map((s) => (
          <div
            key={s.id}
            onClick={() => onSelect(s.id)}
            style={{
              padding: "8px 10px",
              borderRadius: 7,
              cursor: "pointer",
              marginBottom: 3,
              border: s.id === currentSessionId ? "1px solid var(--accent)" : "1px solid transparent",
              background: s.id === currentSessionId ? "var(--surface2)" : "transparent",
            }}
          >
            <div style={{
              fontSize: 12,
              fontWeight: 600,
              fontFamily: "var(--mono)",
              whiteSpace: "nowrap",
              overflow: "hidden",
              textOverflow: "ellipsis",
            }} title={s.id}>
              {s.id.slice(0, 8)}…
            </div>
            <div style={{ fontSize: 10, color: "var(--muted)", marginTop: 2 }}>
              {s.message_count} 条消息 · {s.status === "running" ? "⏳ 运行中" : "⬤ 空闲"}
            </div>
            <div style={{ marginTop: 4 }}>
              <button
                onClick={(e) => { e.stopPropagation(); onDelete(s.id); }}
                style={{ ...btnSmStyle, background: "transparent", color: "var(--muted)", border: "1px solid var(--border)", fontSize: 10 }}
              >
                删除
              </button>
            </div>
          </div>
        ))}
      </div>

      <div style={{ padding: 10, borderTop: "1px solid var(--border)" }}>
        <button onClick={onRefresh} style={{
          width: "100%",
          background: "transparent",
          color: "var(--muted)",
          border: "1px solid var(--border)",
          borderRadius: 6,
          padding: "5px 0",
          fontSize: 11,
          fontWeight: 600,
          cursor: "pointer",
        }}>
          ↻ 刷新列表
        </button>
      </div>
    </aside>
  );
}

const btnSmStyle: React.CSSProperties = {
  background: "var(--accent)",
  color: "#fff",
  border: "none",
  borderRadius: 6,
  padding: "4px 9px",
  fontSize: 11,
  fontWeight: 600,
  cursor: "pointer",
};
