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
  | { role: "toolResult"; name: string; failed: boolean; text: string }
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

function historyRows(ctx: ExtensionContext): Row[] {
  const rows: Row[] = [];
  let size = 0;
  for (const item of ctx.sessionManager.getBranch().toReversed()) {
    if (item.type !== "message") continue;
    const row = entry(item.message);
    if (!row) continue;
    if (rows.length >= MAX_HISTORY_ROWS || size > MAX_HISTORY_CHARS) {
      rows.push({ role: "notice", text: "Показана последняя часть диалога" });
      break;
    }
    size += row.text.length;
    rows.push(row);
  }
  return rows.reverse();
}

export default function chat(pi: ExtensionAPI) {
  let session: ExtensionContext | undefined;
  const requests = createInterface({ input: channel, terminal: false });
  requests.on("line", (line) => {
    const { kind, text }: { kind: string; text?: string } = JSON.parse(line);
    if (!session) return;
    if (kind === "abort") return session.abort();
    if (kind !== "prompt" || typeof text !== "string") return;
    if (!session.isIdle()) return emit("rejected");
    pi.sendUserMessage(text);
  });

  function load(ctx: ExtensionContext) {
    session = ctx;
    emit("ready", {
      rows: historyRows(ctx),
      usage: ctx.getContextUsage()?.percent,
      session: ctx.sessionManager.getSessionId(),
    });
  }

  pi.on("session_start", (_, ctx) => load(ctx));
  pi.on("session_tree", (_, ctx) => load(ctx));
  pi.on("agent_start", () => emit("busy"));
  pi.on("message_update", ({ assistantMessageEvent: part }) => {
    if (part.type === "text_delta") emit("delta", { text: part.delta });
  });
  // Oppi emits no incremental tool output. The result arrives as a completed message.
  pi.on("tool_execution_start", ({ toolName }) => emit("tool", { name: toolName }));
  pi.on("message_end", ({ message }) => {
    const row = entry(message);
    if (row) emit("message", { row });
  });
  pi.on("agent_settled", ({ aborted }, ctx) => {
    emit("idle", { aborted, usage: ctx.getContextUsage()?.percent });
  });
}
