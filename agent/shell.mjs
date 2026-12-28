// One disposable overlay per call. No host child commands, network or shared Pi env.
import { readFileSync } from "node:fs";
const { Bash, OverlayFs } = await import(process.argv[2]);
const fs = new OverlayFs({
  root: process.cwd(), mountPoint: "/workspace", maxFileReadSize: 524288,
  maxMemoryBytes: 64 << 20,
});
const shell = new Bash({ fs, cwd: fs.getMountPoint(), python: true });
const result = await shell.exec(readFileSync(0, "utf8"));
process.stdout.write(result.stdout + result.stderr);
process.exitCode = result.exitCode;
