// AG-UI client: POST RunAgentInput, read the SSE stream, fold events into view state.
// Reconnect: on a dropped stream, GET /agent/runs/{id}/stream with Last-Event-ID.

export type ToolCall = { id: string; name: string; args: string; result?: string; status: "running" | "done" | "error" };
export type Source = { id: string; n: number; title: string; page?: number; text: string; score: number; uri?: string };
export type PlanStep = { title: string; status: string; result?: string; agent?: string };
export type Interrupt = { id: string; reason: string; message?: string; tool_call_id?: string; metadata?: { tool?: string; args?: Record<string, unknown> } };

export type Item =
  | { kind: "user"; id: string; text: string }
  | { kind: "assistant"; id: string; text: string; streaming: boolean }
  | { kind: "tool"; id: string }
  | { kind: "approval"; id: string }
  | { kind: "error"; id: string; text: string; traceId?: string }
  | { kind: "notice"; id: string; text: string };

export type RunStatus = "idle" | "running" | "interrupt" | "error" | "cancelled" | "reconnecting";

export type View = {
  items: Item[];
  tools: Record<string, ToolCall>;
  steps: { name: string; status: "running" | "done"; at: number }[];
  plan: PlanStep[];
  sources: Source[];
  interrupts: Interrupt[];
  subagents: { id: string; name: string; done: boolean }[];
  status: RunStatus;
  runId?: string;
  traceId?: string;
  usage?: { inputTokens?: number; outputTokens?: number; model?: string };
  firstTokenMs?: number;
  startedAt?: number;
};

export const emptyView: View = { items: [], tools: {}, steps: [], plan: [], sources: [], interrupts: [], subagents: [], status: "idle" };

// Graph plumbing nodes are not interesting to a user; everything else shows as a step.
const HIDDEN_STEPS = new Set(["core", "guard_in", "guard_out"]);
const STEP_LABEL: Record<string, string> = {
  agent: "답변 구성", tools: "도구 실행", approve: "승인 확인", planner: "계획 수립", executor: "계획 실행",
  synthesize: "최종 정리", route: "업무 분류", supervisor: "담당 배정", worker: "담당 에이전트 작업",
  attempt: "초안 작성", critic: "답변 검토", call_steps: "고정 절차 실행", answer: "답변 작성",
};
export const stepLabel = (n: string) => STEP_LABEL[n] ?? n;

type Ev = Record<string, any> & { type: string };

export function reduce(v: View, e: Ev): View {
  switch (e.type) {
    case "RUN_STARTED":
      return { ...v, status: "running", runId: e.runId, traceId: e.metadata?.trace_id ?? v.traceId, steps: [], subagents: [], interrupts: [], startedAt: performance.now(), firstTokenMs: undefined };
    case "STEP_STARTED":
      if (HIDDEN_STEPS.has(e.stepName)) return v;
      return { ...v, steps: [...v.steps, { name: e.stepName, status: "running", at: performance.now() }] };
    case "STEP_FINISHED": {
      const steps = [...v.steps];
      for (let i = steps.length - 1; i >= 0; i--) if (steps[i].name === e.stepName && steps[i].status === "running") { steps[i] = { ...steps[i], status: "done" }; break; }
      return { ...v, steps };
    }
    case "TEXT_MESSAGE_START":
      if (v.items.some((i) => i.id === e.messageId)) return v;
      return { ...v, items: [...v.items, { kind: "assistant", id: e.messageId, text: "", streaming: true }] };
    case "TEXT_MESSAGE_CONTENT":
      return {
        ...v,
        firstTokenMs: v.firstTokenMs ?? (v.startedAt ? Math.round(performance.now() - v.startedAt) : undefined),
        items: v.items.map((i) => (i.id === e.messageId && i.kind === "assistant" ? { ...i, text: i.text + e.delta } : i)),
      };
    case "TEXT_MESSAGE_END":
      return { ...v, items: v.items.map((i) => (i.id === e.messageId && i.kind === "assistant" ? { ...i, streaming: false } : i)) };
    case "MESSAGES_SNAPSHOT": {
      // Server rewrote text after streaming (PII restored / output guardrail): replace bubbles.
      const byId = new Map<string, string>(e.messages.map((m: any) => [m.id, m.content]));
      return { ...v, items: v.items.map((i) => (i.kind === "assistant" && byId.has(i.id) ? { ...i, text: byId.get(i.id)! } : i)) };
    }
    case "TOOL_CALL_START":
      return {
        ...v,
        tools: { ...v.tools, [e.toolCallId]: { id: e.toolCallId, name: e.toolCallName, args: "", status: "running" } },
        items: v.items.some((i) => i.id === e.toolCallId) ? v.items : [...v.items, { kind: "tool", id: e.toolCallId }],
      };
    case "TOOL_CALL_ARGS":
      return { ...v, tools: { ...v.tools, [e.toolCallId]: { ...v.tools[e.toolCallId], args: v.tools[e.toolCallId].args + e.delta } } };
    case "TOOL_CALL_RESULT": {
      const t = v.tools[e.toolCallId];
      if (!t) return v;
      const failed = /^(도구 실행 실패|없는 도구|사용자가 실행을 거절)/.test(e.content);
      return { ...v, tools: { ...v.tools, [e.toolCallId]: { ...t, result: e.content, status: failed ? "error" : "done" } } };
    }
    case "STATE_SNAPSHOT":
      return { ...v, plan: e.snapshot.plan ?? v.plan, sources: e.snapshot.sources ?? v.sources };
    case "SUBAGENT_STARTED":
      return { ...v, subagents: [...v.subagents, { id: e.subagentRunId, name: e.name, done: false }] };
    case "SUBAGENT_FINISHED":
      return { ...v, subagents: v.subagents.map((s) => (s.id === e.subagentRunId ? { ...s, done: true } : s)) };
    case "RUN_FINISHED": {
      const o = e.outcome?.type ?? "success";
      if (o === "interrupt") {
        const ints: Interrupt[] = e.outcome.interrupts;
        return { ...v, status: "interrupt", interrupts: ints, items: [...v.items, ...ints.map((i) => ({ kind: "approval" as const, id: i.id }))] };
      }
      if (o === "cancelled") return { ...v, status: "cancelled", items: [...v.items, { kind: "notice", id: crypto.randomUUID(), text: "응답을 중지했어요." }] };
      return { ...v, status: "idle", usage: e.usage?.[0] };
    }
    case "RUN_ERROR":
      return { ...v, status: "error", items: [...v.items, { kind: "error", id: crypto.randomUUID(), text: e.message, traceId: e.metadata?.trace_id ?? v.traceId }] };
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

export type RunArgs = { threadId: string; message?: { id: string; text: string }; resume?: { interrupt_id: string; status: "resolved" | "cancelled"; payload?: unknown }[] };

export async function runAgent(args: RunArgs, onEvent: (e: Ev) => void, signal: AbortSignal, onStatus: (s: RunStatus) => void) {
  const runId = crypto.randomUUID();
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
