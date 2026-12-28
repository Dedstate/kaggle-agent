// Structured messages share the terminal's Pi session. Only slash commands
// and interactive terminal keys need to go through the terminal editor.
import { Socket } from "node:net";
import { createInterface } from "node:readline";
import type { ExtensionAPI, ExtensionContext } from "@earendil-works/pi-coding-agent";

const channel = new Socket({ fd: Number(process.env.KA_CHAT_FD), readable: true, writable: true });
channel.on("error", () => channel.destroy());
channel.unref();
function emit(kind: string, fields: object = {}) {
  if (channel.writable) channel.write(JSON.stringify({ kind, ...fields }) + "\n");
}

function visible(message: any) {
  const content = message.content;
  if (typeof content === "string") return content;
  return (content ?? [])
    .filter((c: any) => c.type === "text")
    .map((c: any) => c.text)
    .join("\n");
}

function entry(message: any) {
  const { role, stopReason } = message;
  if (role === "toolResult") {
    const text = visible(message);
    return {
      role,
      name: message.toolName,
      failed: message.isError,
      text: text.length > 3000 ? text.slice(0, 3000) + "\n… Полный вывод доступен в терминале" : text,
    };
  }
  if (role !== "assistant" && role !== "user") return;
  const text = visible(message);
  const error = stopReason === "error" ? message.errorMessage || "Ошибка модели" : null;
  if (text || error || stopReason === "aborted") {
    return { role, text, error, aborted: stopReason === "aborted" };
  }
}

export default function chat(pi: ExtensionAPI) {
  let session: ExtensionContext | undefined;
  const requests = createInterface({ input: channel, terminal: false });
  requests.on("line", (line) => {
    const { kind, text } = JSON.parse(line);
    if (!session) return;
    if (kind === "abort") session.abort();
    if (kind === "prompt" && typeof text === "string") {
      if (session.isIdle()) pi.sendUserMessage(text);
      else emit("rejected");
    }
  });
  function load(ctx: ExtensionContext) {
    session = ctx;
    const rows = [];
    let size = 0;
    for (const item of ctx.sessionManager.getBranch().slice().reverse()) {
      if (item.type !== "message") continue;
      const row = entry(item.message);
      if (!row) continue;
      if (rows.length >= 150 || size > 200000) {
        rows.push({ role: "notice", text: "Показана последняя часть диалога" });
        break;
      }
      size += row.text.length;
      rows.push(row);
    }
    emit("ready", {
      rows: rows.reverse(),
      usage: ctx.getContextUsage()?.percent,
      session: ctx.sessionManager.getSessionId(),
    });
  }
  pi.on("session_start", (_, ctx) => load(ctx));
  pi.on("session_tree", (_, ctx) => load(ctx));
  pi.on("agent_start", () => emit("busy"));
  pi.on("message_update", (event) => {
    const part = event.assistantMessageEvent;
    if (part.type === "text_delta") emit("delta", { text: part.delta });
  });
  pi.on("message_end", (event) => {
    const row = entry(event.message);
    if (row) emit("message", { row });
  });
  pi.on("tool_execution_start", (event) => emit("tool", { name: event.toolName }));
  pi.on("agent_settled", (event, ctx) => {
    emit("idle", { aborted: event.aborted, usage: ctx.getContextUsage()?.percent });
  });
}
