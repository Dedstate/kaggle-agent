// Developer build only. A notebook needs neither npm nor a network connection.
import { build } from "esbuild";
import { readFileSync, writeFileSync } from "node:fs";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const notices = [
  "agent/ui/node_modules/@xterm/xterm",
  "agent/ui/node_modules/@xterm/addon-fit",
  "node_modules/marked",
  "node_modules/highlight.js",
]
  .map((dir) => dir + "\n" + readFileSync(root + dir + "/LICENSE", "utf8"))
  .join("\n");
const { outputFiles } = await build({
  absWorkingDir: root,
  entryPoints: ["agent/ui/chat.js"],
  loader: { ".html": "text", ".css": "text" },
  banner: { js: "/*!\n" + notices.trimEnd() + "\n*/" },
  bundle: true,
  minify: true,
  charset: "utf8",
  target: "es2022",
  write: false,
});
const output = root + "agent/ui/widget.js";
const js = outputFiles[0].text;
if (/<\/script/i.test(js)) throw Error("Unsafe inline script");
if (process.argv.includes("--check")) {
  if (readFileSync(output, "utf8") !== js)
    throw Error("Regenerate agent/ui/widget.js with node scripts/build.mjs");
} else writeFileSync(output, js);
