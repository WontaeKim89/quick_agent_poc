// AG-UI client: POST RunAgentInput, read the SSE stream, fold events into view state (one card per run).
// Reconnect: on a dropped stream, GET /agent/runs/{id}/stream with Last-Event-ID.

export type ToolCall = { id: string; name: string; args: string; result?: string; status: "running" | "done" | "error" };
export type Source = { id: string; n: number; title: string; page?: number; text: string; score: number; uri?: string };
export type PlanStep = { title: string; status: string; result?: string; agent?: string };
export type Interrupt = { id: string; reason: string; message?: string; tool_call_id?: string; metadata?: { tool?: string; args?: Record<string, unknown> } };

// One run = one card in the chat. Everything the user sees about that answer lives on it.
export type Run = {
  id: string;
  text: string;
  phase: "understand" | "lookup" | "write" | "done";
  tools: string[];
  sources: Source[];
  plan: PlanStep[];
  outcome?: "success" | "interrupt" | "cancelled" | "error";
  traceId?: string;
};

export type Item =
  | { kind: "user"; id: string; text: string }
  | { kind: "run"; id: string }
  | { kind: "approval"; id: string; intr: Interrupt }
  | { kind: "error"; id: string; text: string };

export type RunStatus = "idle" | "running" | "interrupt" | "error" | "cancelled" | "reconnecting";

export type View = {
  items: Item[];
  runs: Record<string, Run>;
  tools: Record<string, ToolCall>;
  interrupts: Interrupt[];
  status: RunStatus;
  runId?: string;
};

export const emptyView: View = { items: [], runs: {}, tools: {}, interrupts: [], status: "idle" };

type Ev = Record<string, any> & { type: string };

const patch = (v: View, f: (r: Run) => Partial<Run>): View => {
  const r = v.runId ? v.runs[v.runId] : undefined;
  return r ? { ...v, runs: { ...v.runs, [r.id]: { ...r, ...f(r) } } } : v;
};

export function reduce(v: View, e: Ev): View {
  switch (e.type) {
    case "RUN_STARTED": {
      const run: Run = { id: e.runId, text: "", phase: "understand", tools: [], sources: [], plan: [], traceId: e.metadata?.trace_id };
      return { ...v, status: "running", runId: e.runId, interrupts: [], runs: { ...v.runs, [e.runId]: run }, items: [...v.items, { kind: "run", id: e.runId }] };
    }
    case "TEXT_MESSAGE_CONTENT":
      return patch(v, (r) => ({ text: r.text + e.delta, phase: "write" }));
    case "TEXT_MESSAGE_START":
      // a second answer message in the same run starts a new paragraph
      return patch(v, (r) => (r.text ? { text: r.text + "\n\n" } : {}));
    case "MESSAGES_SNAPSHOT": {
      // Server rewrote text after streaming (PII restored / output guardrail): take the final text.
      const last = [...(e.messages ?? [])].reverse().find((m: any) => m.role === "assistant" && m.content);
      return last ? patch(v, () => ({ text: last.content })) : v;
    }
    case "TOOL_CALL_START":
      return patch({ ...v, tools: { ...v.tools, [e.toolCallId]: { id: e.toolCallId, name: e.toolCallName, args: "", status: "running" } } },
        (r) => ({ tools: [...r.tools, e.toolCallId], phase: "lookup" }));
    case "TOOL_CALL_ARGS": {
      const t = v.tools[e.toolCallId];
      return t ? { ...v, tools: { ...v.tools, [t.id]: { ...t, args: t.args + e.delta } } } : v;
    }
    case "TOOL_CALL_RESULT": {
      const t = v.tools[e.toolCallId];
      if (!t) return v;
      const failed = /^(도구 실행 실패|없는 도구|사용자가 실행을 거절)/.test(e.content);
      return { ...v, tools: { ...v.tools, [t.id]: { ...t, result: e.content, status: failed ? "error" : "done" } } };
    }
    case "STATE_SNAPSHOT":
      return patch(v, (r) => ({ plan: e.snapshot.plan ?? r.plan, sources: e.snapshot.sources ?? r.sources }));
    case "RUN_FINISHED": {
      const o = e.outcome?.type ?? "success";
      if (o === "interrupt") {
        const ints: Interrupt[] = e.outcome.interrupts;
        return { ...patch(v, () => ({ outcome: "interrupt", phase: "done" })), status: "interrupt", interrupts: ints, items: [...v.items, ...ints.map((i) => ({ kind: "approval" as const, id: i.id, intr: i }))] };
      }
      if (o === "cancelled") return { ...patch(v, () => ({ outcome: "cancelled" })), status: "cancelled" };
      return { ...patch(v, () => ({ outcome: "success", phase: "done" })), status: "idle" };
    }
    case "RUN_ERROR":
      return { ...patch(v, () => ({ outcome: "error" })), status: "error", items: [...v.items, { kind: "error", id: crypto.randomUUID(), text: e.message }] };
    default:
      return v;
  }
}

async function* sse(res: Response): AsyncGenerator<{ id?: number; data: string }> {
  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buf += value;
    let cut;
    while ((cut = buf.indexOf("\n\n")) >= 0) {
      const block = buf.slice(0, cut);
      buf = buf.slice(cut + 2);
      let id: number | undefined;
      const data: string[] = [];
      for (const line of block.split("\n")) {
        if (line.startsWith("id:")) id = Number(line.slice(3));
        else if (line.startsWith("data:")) data.push(line.slice(5).trimStart());
      }
      if (data.length) yield { id, data: data.join("\n") };
    }
  }
}

export type RunArgs = { threadId: string; runId?: string; message?: { id: string; text: string }; resume?: { interrupt_id: string; status: "resolved" | "cancelled"; payload?: unknown }[] };

export async function runAgent(args: RunArgs, onEvent: (e: Ev) => void, signal: AbortSignal, onStatus: (s: RunStatus) => void) {
  const runId = args.runId ?? crypto.randomUUID();
  const body = {
    threadId: args.threadId, runId, state: {}, tools: [], context: [], forwardedProps: { user: { id: "demo-user", roles: ["customer"] } },
    messages: args.message ? [{ id: args.message.id, role: "user", content: args.message.text }] : [],
    ...(args.resume ? { resume: args.resume.map((r) => ({ interruptId: r.interrupt_id, status: r.status, payload: r.payload })) } : {}),
  };
  let lastId = -1;
  let finished = false;
  const consume = async (res: Response) => {
    if (!res.ok) throw new Error(`서버 응답 ${res.status}`);
    for await (const m of sse(res)) {
      if (m.id !== undefined) lastId = m.id;
      const e = JSON.parse(m.data) as Ev;
      if (e.type === "RUN_FINISHED" || e.type === "RUN_ERROR") finished = true;
      onEvent(e);
    }
  };
  await consume(await fetch("/agent/run", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal }));
  // Stream ended without a terminal event: the connection dropped. Re-attach and replay.
  for (let attempt = 0; !finished && !signal.aborted && attempt < 5; attempt++) {
    onStatus("reconnecting");
    await new Promise((r) => setTimeout(r, 600 * (attempt + 1)));
    const res = await fetch(`/agent/runs/${runId}/stream`, { headers: { "Last-Event-ID": String(lastId) }, signal });
    if (res.status === 404) break;
    onStatus("running");
    await consume(res);
  }
  if (!finished && !signal.aborted) throw new Error("연결이 끊겨 응답을 받지 못했어요.");
  return runId;
}

export const cancelRun = (runId: string) => fetch(`/agent/runs/${runId}/cancel`, { method: "POST" });
export const sendFeedback = (threadId: string, messageId: string, score: 1 | -1) =>
  fetch("/agent/feedback", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ thread_id: threadId, message_id: messageId, score }) });
