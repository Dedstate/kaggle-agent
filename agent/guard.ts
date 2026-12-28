// Explicitly loaded even with --no-extensions. Policy for Pi tools, not an OS sandbox.
import { appendFileSync, existsSync, lstatSync, realpathSync, readFileSync } from "node:fs";
import { join, relative, resolve, sep } from "node:path";
import { spawnSync } from "node:child_process";
import { CustomEditor, type ExtensionAPI } from "@earendil-works/pi-coding-agent";

const root = realpathSync(process.cwd());
const config = process.env.PI_CODING_AGENT_DIR!;
const readRoots = [root, resolve(process.env.KA_SKILLS!), join(config, "pi-shake")];
const permitted = new Set((process.env.KA_TOOLS || "").split(","));
const limit = 512 * 1024;

function checkPath(raw: string, write: boolean, search = false) {
  if (!raw || typeof raw !== "string" || raw.startsWith("@") || raw.startsWith("~") || raw.includes("\0"))
    throw Error("Use a workspace-relative path");
  const file = resolve(root, raw);
  if (search && file === root) return file;
  const base = (write || search ? [root] : readRoots).find(dir => file.startsWith(dir + sep));
  if (!base) throw Error("Outside allowed directories");
  let cur = base;
  const parts = relative(base, file).split(sep);
  for (const part of parts) {
    if (part.startsWith(".") || /^(node_modules|__pycache__|venv|auth\.json|kaggle\.json|.*\.(key|pem|gguf))$/i.test(part))
      throw Error("Private or reserved path");
    cur = join(cur, part);
    try {
      const st = lstatSync(cur);
      if (st.isSymbolicLink() || (cur === file && !(search && st.isDirectory()) && (!st.isFile() || st.nlink > 1 || st.size > limit)))
        throw Error("Unsafe or oversized file");
    } catch (e: any) {
      if (e.code !== "ENOENT") throw e;
    }
  }
  if (existsSync(base) && realpathSync(base) !== base) throw Error("Linked root");
  return file;
}

function record(tool: string, status: string, id?: string) {
  appendFileSync(process.env.KA_AUDIT!, JSON.stringify({v:1, time:Date.now(), id, tool, status}) + "\n");
}

class HiddenEditor extends CustomEditor {
  render(_width: number) { return []; }
}

export default function guard(pi: ExtensionAPI) {
  if (process.env.KA_EVAL === "1") {
    pi.on("before_provider_request", event => ({
      ...(event.payload as object), temperature: 0, seed: 42, cache_prompt: false,
    }));
  }
  let hidden = false;
  function editor(ctx: any) {
    if (ctx.hasUI)
      ctx.ui.setEditorComponent(hidden ? (t:any, theme:any, kb:any) => new HiddenEditor(t,theme,kb) : undefined);
  }
  pi.on("session_start", async (_,ctx) => {
    record("guard", "ready");
    ctx.ui.setStatus("guard", "Guard · " + process.env.KA_MODE);
  });
  pi.registerCommand("editor", {description:"Toggle native editor", handler:async (_,ctx) => {
    hidden = !hidden; editor(ctx);
  }});
  pi.on("user_bash", () => ({result:{output:"Shell disabled",exitCode:1,cancelled:false,truncated:false}}));
  pi.on("tool_call", async event => {
    const name = event.toolName;
    try {
      if (!permitted.has(name)) throw Error("Tool disabled");
      // A broken extension must never silently restore Pi's host shell.
      if (name === "bash" && !pi.getAllTools().find(t => t.name === name)?.sourceInfo.path.endsWith("/oppi.ts"))
        throw Error("Virtual shell unavailable");
      if (["ls","find","grep"].includes(name)) {
        const input = event.input as any;
        input.path = checkPath(input.path ?? ".", false, true);
      }
      if (name === "read" || name === "write" || name === "edit") {
        const input = event.input as any;
        const write = name !== "read";
        if (write && process.env.KA_MODE !== "coding") throw Error("Read-only profile");
        if (write && Buffer.byteLength(JSON.stringify(input)) > limit) throw Error("Edit too large");
        input.path = checkPath(input.path, write);
      }
      record(name, "allowed", event.toolCallId);
    } catch (e: any) {
      record(name, "blocked", event.toolCallId);
      return {block:true, reason:"Guard: " + e.message};
    }
  });
  pi.on("tool_execution_end", async event => {
    record(event.toolName, event.isError ? "error" : "done", event.toolCallId);
  });
  pi.on("tool_result", async event => {
    if (event.isError || !["write","edit"].includes(event.toolName)) return;
    let message: string;
    let failed = false;
    try {
      const file = checkPath((event.input as any).path, true);
      if (event.toolName === "write" && readFileSync(file, "utf8") !== (event.input as any).content)
        throw Error("Read-back differs from requested content");
      const result = spawnSync(process.env.KA_PYTHON!, ["-I", process.env.KA_VERIFY!, file], {
        timeout:5000, encoding:"utf8", maxBuffer:16384
      });
      failed = result.status !== 0;
      message = (result.stdout || result.stderr || result.error?.message || "verification unavailable").slice(0,800);
    } catch (e: any) { failed = true; message = e.message; }
    record(event.toolName, failed ? "failed" : "verified", event.toolCallId);
    return {isError:failed, content:[...event.content, {type:"text" as const,
      text:"CPU Verify (file saved): " + message}]};
  });
}
