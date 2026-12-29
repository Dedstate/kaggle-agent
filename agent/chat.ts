// Chat and terminal share one Pi session. Only slash commands and keystrokes need the PTY.
import { Socket } from "node:net";
import { createInterface } from "node:readline";
import type { ExtensionAPI, ExtensionContext, MessageEndEvent } from "@earendil-works/pi-coding-agent";

const MAX_TOOL_CHARS = 3000;
const MAX_HISTORY_ROWS = 150;
const MAX_HISTORY_CHARS = 200_000;

type Message = MessageEndEvent["message"];
type ChatMessage = Extract<Message, { role: "user" | "assistant" | "toolResult" }>;
type Row =
  | {
      role: "toolResult";
      id: string;
      name: string;
      failed: boolean;
      text: string;
      args?: string;
      subject?: string;
    }
  | { role: "user" | "assistant"; text: string; error: string | null; aborted: boolean }
  | { role: "notice"; text: string };

const channel = new Socket({ fd: Number(process.env.KA_CHAT_FD), readable: true, writable: true });
channel.on("error", () => channel.destroy());
channel.unref();

function emit(kind: string, fields: object = {}) {
  if (channel.writable) channel.write(JSON.stringify({ kind, ...fields }) + "\n");
}

function visibleText({ content }: ChatMessage): string {
  if (typeof content === "string") return content;
  const lines: string[] = [];
  for (const part of content ?? []) {
    if (part.type === "text") lines.push(part.text);
  }
  return lines.join("\n");
}

function entry(message: Message): Row | undefined {
  const { role } = message;
  if (role === "toolResult") {
    const text = visibleText(message);
    return {
      role,
      id: message.toolCallId,
      name: message.toolName,
      failed: message.isError,
      text:
        text.length > MAX_TOOL_CHARS
          ? text.slice(0, MAX_TOOL_CHARS) + "\n… Полный вывод доступен в терминале"
          : text,
    };
  }
  if (role !== "assistant" && role !== "user") return;

  const text = visibleText(message);
  const aborted = role === "assistant" && message.stopReason === "aborted";
  const error =
    role === "assistant" && message.stopReason === "error" ? message.errorMessage || "Ошибка модели" : null;
  if (text || error || aborted) return { role, text, error, aborted };
}

function preview(args: Record<string, unknown> = {}) {
  const subject = String(args.path ?? args.file_path ?? args.command ?? args.cmd ?? "").slice(0, 180);
  const json = JSON.stringify(args, null, 2);
  return { subject, args: json.length > 1500 ? json.slice(0, 1500) + "…" : json };
}

function historyRows(ctx: ExtensionContext): Row[] {
  const rows: Row[] = [];
  const results = new Map<string, Extract<Row, { role: "toolResult" }>>();
  let size = 0;
  for (const item of ctx.sessionManager.getBranch().toReversed()) {
    if (item.type !== "message") continue;
    if (item.message.role === "assistant") {
      for (const part of item.message.content) {
        if (part.type !== "toolCall") continue;
        const result = results.get(part.id);
        if (result) Object.assign(result, preview(part.arguments));
      }
    }
    const row = entry(item.message);
    if (!row) continue;
    if (rows.length >= MAX_HISTORY_ROWS || size > MAX_HISTORY_CHARS) {
      rows.push({ role: "notice", text: "Показана последняя часть диалога" });
      break;
    }
    if (row.role === "toolResult") results.set(row.id, row);
    size += row.text.length;
    rows.push(row);
  }
  return rows.reverse();
}

export default function chat(pi: ExtensionAPI) {
  let session: ExtensionContext | undefined;
  let pending: number | undefined;
  const requests = createInterface({ input: channel, terminal: false });
  requests.on("line", (line) => {
    const { kind, text, id } = JSON.parse(line);
    if (!session) return;
    if (kind === "abort") return session.abort();
    if (kind !== "prompt" || typeof text !== "string") return;
    if (pending !== undefined || !session.isIdle()) return emit("rejected", { id });
    pending = id;
    try {
      pi.sendUserMessage(text);
    } catch {
      pending = undefined;
      emit("rejected", { id });
    }
  });

  function load(ctx: ExtensionContext) {
    session = ctx;
    pending = undefined;
    emit("ready", {
      rows: historyRows(ctx),
      usage: ctx.getContextUsage()?.tokens,
      session: ctx.sessionManager.getSessionId(),
    });
  }

  pi.on("session_start", (_, ctx) => load(ctx));
  pi.on("session_tree", (_, ctx) => load(ctx));
  pi.on("agent_start", () => {
    emit("busy", { id: pending });
    pending = undefined;
  });
  pi.on("message_update", ({ assistantMessageEvent: part }) => {
    if (part.type === "thinking_delta") emit("thinking_delta", { text: part.delta });
    if (part.type === "thinking_end") emit("thinking_end");
    if (part.type === "text_delta") emit("delta", { text: part.delta });
  });
  // Oppi emits no incremental tool output. The result arrives as a completed message.
  pi.on("tool_execution_start", ({ toolName, toolCallId, args }) =>
    emit("tool", { name: toolName, id: toolCallId, ...preview(args) }),
  );
  pi.on("message_end", ({ message }) => {
    const row = entry(message);
    if (row) emit("message", { row });
  });
  pi.on("agent_settled", ({ aborted }, ctx) => {
    emit("idle", { aborted, usage: ctx.getContextUsage()?.tokens });
  });
}
