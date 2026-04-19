"use client";

type ConnState = "idle" | "ok" | "err" | "checking";

interface Props {
  server: string; setServer: (v: string) => void;
  apiKey: string; setApiKey: (v: string) => void;
  connected: ConnState;
  onConnect: () => void;
}

const badgeStyle: Record<ConnState, React.CSSProperties> = {
  idle:     { background: "#22263a", color: "#7a7f99", border: "1px solid #2e3248" },
  ok:       { background: "#1a3d2a", color: "#4ade80", border: "1px solid #2d7a50" },
  err:      { background: "#3d1a1a", color: "#f87171", border: "1px solid #7a2a2a" },
  checking: { background: "#2d2000", color: "#facc15", border: "1px solid #5a4500" },
};
const badgeLabel: Record<ConnState, string> = {
  idle: "未连接", ok: "已连接", err: "连接失败", checking: "检查中…",
};

export default function Header({ server, setServer, apiKey, setApiKey, connected, onConnect }: Props) {
  return (
    <header style={{
      background: "var(--surface)",
      borderBottom: "1px solid var(--border)",
      padding: "10px 20px",
      display: "flex",
      alignItems: "center",
      gap: 14,
      flexShrink: 0,
    }}>
      <div style={{ display: "flex", alignItems: "center", gap: 8, fontWeight: 700, fontSize: 16 }}>
        <div style={{
          width: 28, height: 28,
          background: "linear-gradient(135deg, var(--accent), var(--accent2))",
          borderRadius: 7,
          display: "flex", alignItems: "center", justifyContent: "center",
          fontSize: 14,
        }}>⚡</div>
        Claude Code Server
      </div>

      <div style={{ display: "flex", alignItems: "center", gap: 10, marginLeft: "auto", flexWrap: "wrap" }}>
        <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--muted)" }}>
          Server
          <input
            type="text"
            value={server}
            onChange={(e) => setServer(e.target.value)}
            style={inputStyle}
            placeholder="http://localhost:8971"
          />
        </label>
        <label style={{ display: "flex", alignItems: "center", gap: 6, fontSize: 12, color: "var(--muted)" }}>
          API Key
          <input
            type="password"
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            style={{ ...inputStyle, width: 180 }}
            placeholder="your-api-key"
          />
        </label>
        <span style={{
          ...badgeStyle[connected],
          fontSize: 11, padding: "3px 9px", borderRadius: 20, fontWeight: 600,
          ...(connected === "checking" ? { animation: "pulse-opacity 1s infinite" } : {}),
        }}>
          {badgeLabel[connected]}
        </span>
        <button onClick={onConnect} style={btnStyle}>连接</button>
      </div>
    </header>
  );
}

const inputStyle: React.CSSProperties = {
  background: "var(--surface2)",
  border: "1px solid var(--border)",
  borderRadius: 6,
  color: "var(--text)",
  fontFamily: "var(--mono)",
  fontSize: 12,
  padding: "5px 10px",
  outline: "none",
  width: 200,
};

const btnStyle: React.CSSProperties = {
  background: "var(--accent)",
  color: "#fff",
  border: "none",
  borderRadius: 6,
  padding: "5px 12px",
  fontSize: 12,
  fontWeight: 600,
  cursor: "pointer",
  whiteSpace: "nowrap",
};
