export interface Session {
  id: string;
  status: "idle" | "running";
  created_at: number;
  message_count: number;
  cwd: string;
  claude_session_id: string | null;
}

export interface HistoryMsg {
  role: "user" | "assistant";
  content: string;
  timestamp: number;
  num_turns?: number;
  total_cost_usd?: number;
}

export type Block =
  | { kind: "thinking"; text: string }
  | { kind: "tool_use"; id: string; tool: string; input: Record<string, unknown> }
  | { kind: "tool_result"; tool_use_id: string; is_error: boolean; output: string }
  | { kind: "cost"; cost_usd: number; num_turns: number };

export interface DisplayMsg {
  id: string;
  role: "user" | "assistant";
  text: string;
  blocks: Block[];
  streaming?: boolean;
}

export type SSEEvent =
  | { type: "text"; text: string }
  | { type: "thinking"; text: string }
  | { type: "tool_use"; id: string; tool: string; input: Record<string, unknown> }
  | { type: "tool_result"; tool_use_id: string; is_error: boolean; output: string }
  | { type: "done"; is_error: boolean; result: string; num_turns: number; total_cost_usd: number; claude_session_id: string }
  | { type: "error"; message: string };
