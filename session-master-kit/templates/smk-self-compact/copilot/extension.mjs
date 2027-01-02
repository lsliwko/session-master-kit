// kit file: "name": "smk-self-compact"
// Copilot CLI extension of the session-master kit: when an answer of the main agent ends with the exact last line
// [[compact now]] and the kit agrees (master.py self-compact), the session compacts itself and gets one nudge.
import { joinSession } from "@microsoft/copilot-sdk/extension";
import { execFile } from "node:child_process";

const session = await joinSession({});
let answer = "";
let tokens = 0;
let busy = false;
let pending = false; // an abort or a compaction cancels the request that waits for the kit
let aborted = false; // ... and an abort also the nudge of a compaction that is already running

const requested = (text) => text.trimEnd().split("\n").at(-1).trim() === "[[compact now]]";

const kit = (extra) => new Promise((resolve, reject) => {
  const args = ["-I", "session-master-kit/master.py", "self-compact", "--provider", "copilot", "--session", session.sessionId, ...extra];
  const run = (python, next) => execFile(python, python === "py" ? ["-3", ...args] : args, { cwd: process.cwd() }, (error, stdout) => {
    if (error && error.code === "ENOENT" && next) next();
    else if (error) reject(error);
    else resolve(JSON.parse(stdout));
  });
  run("python3", () => run("python", process.platform === "win32" ? () => run("py") : undefined));
});

session.on("assistant.message", (event) => {
  if (!event.agentId && !event.data.parentToolCallId) answer = event.data.content ?? "";
});
session.on("session.usage_info", (event) => {
  if (!event.agentId) tokens = event.data.currentTokens;
});
session.on("session.compaction_start", (event) => {
  if (!event.agentId) pending = false;
});
session.on("session.idle", async (event) => {
  const text = answer;
  answer = ""; // one request per answer
  if (event.data?.aborted) {
    pending = false;
    aborted = true;
  }
  if (busy || event.data?.aborted || !requested(text)) return;
  busy = true;
  pending = true;
  aborted = false;
  try {
    const plan = await kit(["--tokens", String(tokens)]);
    if (!plan.compact || !pending) return;
    const result = await session.rpc.history.compact();
    if (!result.success) throw new Error("the host refused the compaction");
    await kit(["--done"]);
    if (!aborted) await session.send({ prompt: plan.nudge });
  } catch (error) {
    await kit(["--failed", String(error)]).catch(() => {}); // one line in the kit's log, no repeat
  } finally {
    busy = false;
  }
});
