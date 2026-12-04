// Main window -> debug window (/debug/) over BroadcastChannel. Same origin, so no server involved.
// The main window keeps the raw events of the last runs in memory and replays them when a debug
// window opens late ("hello" -> "snapshot"). Only events this tab already received are shared.

export type DebugEvent = { at: number; e: Record<string, any> & { type: string } };
export type DebugRun = { runId: string; question: string; startedAt: number; events: DebugEvent[] };
export type DebugMsg =
  | { type: "hello" }
  | { type: "snapshot"; runs: DebugRun[]; brand: string }
  | { type: "event"; runId: string; question: string; ev: DebugEvent }
  | { type: "bye" };

const KEEP = 20; // ponytail: in-memory ring of recent runs; full history lives in Langfuse
export const channelName = (tab: string) => `wl-debug:${tab}`;

export function createDebugBus(brand: () => string) {
  const tab = crypto.randomUUID().slice(0, 8);
  const ch = new BroadcastChannel(channelName(tab));
  const runs: DebugRun[] = [];
  let question = "";

  ch.onmessage = ({ data }: MessageEvent<DebugMsg>) => {
    if (data.type === "hello") ch.postMessage({ type: "snapshot", runs, brand: brand() } satisfies DebugMsg);
  };
  addEventListener("pagehide", () => ch.postMessage({ type: "bye" } satisfies DebugMsg));

  return {
    tab,
    /** The next run belongs to this question (empty = resume after approval). */
    ask(text: string) { question = text; },
    publish(runId: string | undefined, e: DebugEvent["e"]) {
      const id = e.type === "RUN_STARTED" ? e.runId : runId ?? "client";
      let run = runs.find((r) => r.runId === id);
      if (!run) {
        run = { runId: id, question: question || "승인 후 이어서 실행", startedAt: Date.now(), events: [] };
        runs.push(run);
        if (runs.length > KEEP) runs.shift();
        question = "";
      }
      const ev = { at: Date.now(), e };
      run.events.push(ev);
      ch.postMessage({ type: "event", runId: id, question: run.question, ev } satisfies DebugMsg);
    },
    open() {
      // Named window: pressing twice focuses the same window instead of opening another.
      // Open empty first so an already-open debug window is focused, not reloaded.
      const w = window.open("", "wl-debug");
      if (!w) return false;
      const url = `/debug/?tab=${tab}`;
      if (!w.location.href.endsWith(url)) w.location.href = url;
      w.focus();
      return true;
    },
  };
}
