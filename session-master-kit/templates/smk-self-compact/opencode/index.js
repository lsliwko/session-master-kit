// kit file: "name": "smk-self-compact"
// OpenCode plugin of the session-master kit: after each answer the kit decides whether the session compacts itself
// (marker [[compact now]], setting "Self-compaction") and makes the call: master.py self-compact.
import { spawn } from "node:child_process";

export default {
  id: "smk-self-compact",
  setup(ctx) {
    const stop = new AbortController();
    void (async () => {
      for await (const event of ctx.event.subscribe({ types: ["session.execution.succeeded"], signal: stop.signal })) {
        const id = (event.data ?? event.properties)?.sessionID;
        if (event.type !== "session.execution.succeeded" || !id) continue;
        const run = (python, next) => {
          const child = spawn(python, ["-I", "session-master-kit/master.py", "self-compact", "--provider", "opencode", "--session", id],
            { cwd: ctx.location.directory, stdio: "ignore" });
          child.on("error", () => next?.());
        };
        run("python3", () => run("python", () => console.log("smk-self-compact: no Python interpreter starts")));
      }
    })().catch((error) => console.log(`smk-self-compact: ${error}`));
    return () => stop.abort();
  },
};
