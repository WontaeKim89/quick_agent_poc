import { useCallback, useEffect, useReducer, useRef, useState } from "react";
import { cancelRun, emptyView, reduce, runAgent, sendFeedback, stepLabel, type Interrupt, type Item, type RunStatus, type Source, type ToolCall, type View } from "./agui";
import { Icon } from "./icons";
import { Markdown } from "./md";

type Info = {
  name: string; description: string; pattern: string; env: string;
  features?: { knowledge?: boolean; approval?: boolean; pii?: boolean };
  ui: { brand?: string; greeting?: string; suggestions?: string[]; theme?: { accent?: string; accent_ink?: string; radius?: number } };
};

type Action = { type: "event"; e: any } | { type: "user"; id: string; text: string } | { type: "status"; s: RunStatus } | { type: "reset" } | { type: "error"; text: string };

function viewReducer(v: View, a: Action): View {
  switch (a.type) {
    case "event": return reduce(v, a.e);
    case "user": return { ...v, items: [...v.items, { kind: "user", id: a.id, text: a.text }], status: "running" };
    case "status": return { ...v, status: a.s };
    case "error": return { ...v, status: "error", items: [...v.items, { kind: "error", id: crypto.randomUUID(), text: a.text, traceId: v.traceId }] };
    case "reset": return emptyView;
  }
}

const newThread = () => `th-${crypto.randomUUID().slice(0, 8)}`;

export default function App() {
  const [info, setInfo] = useState<Info | null>(null);
  const [infoError, setInfoError] = useState(false);
  const [view, dispatch] = useReducer(viewReducer, emptyView);
  const [thread, setThread] = useState(newThread);
  const [tab, setTab] = useState<"progress" | "plan" | "sources">("progress");
  const [focusSource, setFocusSource] = useState<number | null>(null);
  const [panelOpen, setPanelOpen] = useState(false);
  const [theme, setTheme] = useState<"light" | "dark">(() => (matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light"));
  const abort = useRef<AbortController | null>(null);
  const scroller = useRef<HTMLDivElement>(null);

  useEffect(() => {
    fetch("/agent/info").then((r) => r.json()).then(setInfo).catch(() => setInfoError(true));
  }, []);

  // White-label: the domain's theme tokens override the defaults at runtime.
  useEffect(() => {
    const t = info?.ui.theme;
    const root = document.documentElement;
    if (t?.accent) root.style.setProperty("--brand", t.accent);
    if (t?.accent_ink) root.style.setProperty("--brand-ink", t.accent_ink);
    if (t?.radius) root.style.setProperty("--radius", `${t.radius}px`);
    if (info) document.title = info.ui.brand ?? info.name;
  }, [info]);

  useEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  useEffect(() => { scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" }); }, [view.items, view.tools]);
  useEffect(() => { if (view.sources.length && view.status === "running") setTab("sources"); }, [view.sources.length]);
  useEffect(() => { if (view.plan.length && view.status === "running") setTab("plan"); }, [view.plan.length]);

  const busy = view.status === "running" || view.status === "reconnecting";

  const start = useCallback(async (args: Parameters<typeof runAgent>[0]) => {
    abort.current = new AbortController();
    try {
      await runAgent(args, (e) => dispatch({ type: "event", e }), abort.current.signal, (s) => dispatch({ type: "status", s }));
    } catch (err) {
      if (!abort.current.signal.aborted) dispatch({ type: "error", text: (err as Error).message });
    }
  }, []);

  const send = (text: string) => {
    const t = text.trim();
    if (!t || busy) return;
    const id = crypto.randomUUID();
    dispatch({ type: "user", id, text: t });
    start({ threadId: thread, message: { id, text: t } });
  };

  const stop = () => { if (view.runId) cancelRun(view.runId); };

  const answer = (intr: Interrupt, payload: { action: string; args?: Record<string, unknown> }) => {
    dispatch({ type: "status", s: "running" });
    start({ threadId: thread, resume: [{ interrupt_id: intr.id, status: "resolved", payload }] });
  };

  const cite = (n: number) => { setTab("sources"); setFocusSource(n); setPanelOpen(true); };
  const reset = () => { abort.current?.abort(); dispatch({ type: "reset" }); setThread(newThread()); setFocusSource(null); };

  const brand = info?.ui.brand ?? info?.name ?? "";
  const lastAssistant = [...view.items].reverse().find((i) => i.kind === "assistant")?.id;

  return (
    <div className="app">
      <header className="top">
        <div className="brand">
          <span className="mark" aria-hidden="true">{brand.slice(0, 1)}</span>
          <div className="brand-txt">
            {info ? <b>{brand}</b> : <span className="sk sk-line" style={{ width: 140 }} />}
            <small>{info?.description ?? " "}</small>
          </div>
        </div>
        <div className="top-meta">
          {info && <span className="chip"><Icon name="layers" size={14} />{info.pattern}</span>}
          {info && <span className={`chip env-${info.env}`}>{info.env}</span>}
          <StatusChip status={view.status} />
        </div>
        <div className="top-actions">
          <button className="btn ghost" onClick={reset} title="새 대화"><Icon name="plus" /> <span className="hide-sm">새 대화</span></button>
          <button className="btn ghost icon-only" onClick={() => setTheme(theme === "dark" ? "light" : "dark")} aria-label="테마 전환"><Icon name={theme === "dark" ? "sun" : "moon"} /></button>
          <button className="btn ghost icon-only show-sm" onClick={() => setPanelOpen(!panelOpen)} aria-label="진행·출처 패널"><Icon name="panel" /></button>
        </div>
      </header>

      <main className="body">
        <section className="chat" aria-label="대화">
          <div className="scroll" ref={scroller}>
            {infoError && <ErrorCard text="에이전트 서버에 연결하지 못했어요. API 가 실행 중인지 확인해 주세요." onRetry={() => location.reload()} />}
            {!view.items.length && !infoError && <Welcome info={info} onPick={send} />}
            <div className="thread">
              {view.items.map((it) => (
                <Row key={it.id} item={it} view={view} onCite={cite} onAnswer={answer} streamingLast={busy && it.id === lastAssistant}
                  onFeedback={(score) => sendFeedback(thread, it.id, score)} onRetry={() => { const u = [...view.items].reverse().find((x) => x.kind === "user"); if (u && u.kind === "user") send(u.text); }} />
              ))}
              {busy && view.items[view.items.length - 1]?.kind === "user" && <Thinking steps={view.steps} />}
            </div>
          </div>
          <Composer busy={busy} onSend={send} onStop={stop} disabled={!info || view.status === "interrupt"} interrupt={view.status === "interrupt"} example={info?.ui.suggestions?.[0]} />
        </section>

        <aside className={`side ${panelOpen ? "open" : ""}`} aria-label="진행 상황과 근거">
          <div className="tabs" role="tablist">
            <TabBtn id="progress" cur={tab} set={setTab} icon="pulse" label="진행" count={view.steps.length} />
            <TabBtn id="plan" cur={tab} set={setTab} icon="layers" label="계획" count={view.plan.length} />
            <TabBtn id="sources" cur={tab} set={setTab} icon="doc" label="출처" count={view.sources.length} />
          </div>
          <div className="side-body">
            {tab === "progress" && <Progress view={view} />}
            {tab === "plan" && <Plan view={view} />}
            {tab === "sources" && <Sources sources={view.sources} focus={focusSource} />}
          </div>
          <RunMeta view={view} />
        </aside>
      </main>
    </div>
  );
}

function StatusChip({ status }: { status: RunStatus }) {
  const map: Record<RunStatus, [string, string]> = {
    idle: ["대기", "ok"], running: ["응답 중", "info"], reconnecting: ["재연결 중", "warn"],
    interrupt: ["승인 대기", "warn"], error: ["오류", "danger"], cancelled: ["중지됨", "muted"],
  };
  const [label, tone] = map[status];
  return <span className={`chip tone-${tone}`} role="status"><i className={`dot ${status === "running" ? "live" : ""}`} />{label}</span>;
}

function TabBtn({ id, cur, set, icon, label, count }: { id: "progress" | "plan" | "sources"; cur: string; set: (t: any) => void; icon: string; label: string; count: number }) {
  return (
    <button role="tab" aria-selected={cur === id} className={`tab ${cur === id ? "on" : ""}`} onClick={() => set(id)}>
      <Icon name={icon} size={16} />{label}{count > 0 && <span className="badge num">{count}</span>}
    </button>
  );
}

function Welcome({ info, onPick }: { info: Info | null; onPick: (t: string) => void }) {
  if (!info) return <div className="welcome"><span className="sk sk-title" /><span className="sk sk-line" /><div className="sugs">{[0, 1, 2, 3].map((i) => <span key={i} className="sk sk-card" />)}</div></div>;
  return (
    <div className="welcome">
      <span className="mark lg" aria-hidden="true">{(info.ui.brand ?? info.name).slice(0, 1)}</span>
      <h1>{info.ui.brand ?? info.name}</h1>
      <p className="lead">{info.ui.greeting ?? info.description}</p>
      <div className="sugs">
        {(info.ui.suggestions ?? []).map((s) => (
          <button key={s} className="sug" onClick={() => onPick(s)}><Icon name="search" size={16} /><span>{s}</span><Icon name="chevron" size={16} className="go" /></button>
        ))}
      </div>
      <ul className="caps">
        {info.features?.knowledge && <li><Icon name="doc" size={16} />답변마다 근거 문서와 페이지를 붙여요</li>}
        {info.features?.approval && <li><Icon name="shield" size={16} />되돌릴 수 없는 처리는 승인 후 실행해요</li>}
        <li><Icon name="tool" size={16} />필요한 도구를 골라 실행하고 과정을 오른쪽에 보여 줘요</li>
        {info.features?.pii && <li><Icon name="lock" size={16} />전화·카드·주민번호는 모델에 보내기 전에 가려요</li>}
      </ul>
    </div>
  );
}

function Thinking({ steps }: { steps: View["steps"] }) {
  const cur = [...steps].reverse().find((s) => s.status === "running");
  return <div className="thinking" aria-live="polite"><span className="bars"><i /><i /><i /></span>{cur ? `${stepLabel(cur.name)} 중` : "요청을 확인하고 있어요"}</div>;
}

function Row({ item, view, onCite, onAnswer, onFeedback, onRetry, streamingLast }: {
  item: Item; view: View; onCite: (n: number) => void; onAnswer: (i: Interrupt, p: any) => void;
  onFeedback: (s: 1 | -1) => void; onRetry: () => void; streamingLast: boolean;
}) {
  switch (item.kind) {
    case "user": return <div className="msg user"><div className="bubble">{item.text}</div></div>;
    case "assistant": return <Assistant text={item.text} streaming={item.streaming || streamingLast} onCite={onCite} onFeedback={onFeedback} />;
    case "tool": return <ToolCard t={view.tools[item.id]} />;
    case "approval": {
      const intr = view.interrupts.find((i) => i.id === item.id);
      return <ApprovalCard intr={intr} pending={view.status === "interrupt" && !!intr} onAnswer={onAnswer} />;
    }
    case "error": return <ErrorCard text={item.text} traceId={item.traceId} onRetry={onRetry} />;
    case "notice": return <div className="notice"><Icon name="stop" size={14} />{item.text}</div>;
  }
}

function Assistant({ text, streaming, onCite, onFeedback }: { text: string; streaming: boolean; onCite: (n: number) => void; onFeedback: (s: 1 | -1) => void }) {
  const [rated, setRated] = useState<1 | -1 | null>(null);
  const [copied, setCopied] = useState(false);
  if (!text) return null;
  return (
    <div className="msg assistant">
      <div className="md"><Markdown text={text} onCite={onCite} />{streaming && <span className="caret" aria-hidden="true" />}</div>
      {!streaming && (
        <div className="msg-actions">
          <button className={`btn tiny ghost ${rated === 1 ? "on" : ""}`} onClick={() => { setRated(1); onFeedback(1); }} aria-label="도움이 됐어요"><Icon name="up" size={15} /></button>
          <button className={`btn tiny ghost ${rated === -1 ? "on" : ""}`} onClick={() => { setRated(-1); onFeedback(-1); }} aria-label="도움이 안 됐어요"><Icon name="down" size={15} /></button>
          <button className="btn tiny ghost" onClick={() => { navigator.clipboard.writeText(text); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>
            <Icon name={copied ? "check" : "copy"} size={15} />{copied ? "복사됨" : "복사"}
          </button>
        </div>
      )}
    </div>
  );
}

function prettyArgs(args: string) {
  try { return Object.entries(JSON.parse(args || "{}")).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join(" · "); }
  catch { return args; }
}

function ToolCard({ t }: { t?: ToolCall }) {
  const [open, setOpen] = useState(false);
  if (!t) return null;
  const tone = t.status === "running" ? "info" : t.status === "error" ? "danger" : "ok";
  return (
    <div className={`tool tone-${tone}`}>
      <button className="tool-head" onClick={() => setOpen(!open)} aria-expanded={open}>
        <span className="tool-ico">{t.status === "running" ? <span className="spin" /> : <Icon name={t.status === "error" ? "alert" : "tool"} size={16} />}</span>
        <span className="tool-name mono">{t.name}</span>
        <span className="tool-args">{prettyArgs(t.args)}</span>
        <span className={`chip tone-${tone}`}>{t.status === "running" ? "실행 중" : t.status === "error" ? "실패" : "완료"}</span>
        <Icon name="chevron" size={16} className={`caret-ico ${open ? "rot" : ""}`} />
      </button>
      {open && <pre className="tool-out">{t.result ?? "결과를 기다리는 중이에요."}</pre>}
    </div>
  );
}

function ApprovalCard({ intr, pending, onAnswer }: { intr?: Interrupt; pending: boolean; onAnswer: (i: Interrupt, p: any) => void }) {
  const args = (intr?.metadata?.args ?? {}) as Record<string, unknown>;
  const [edit, setEdit] = useState(false);
  const [vals, setVals] = useState<Record<string, string>>(() => Object.fromEntries(Object.entries(args).map(([k, v]) => [k, String(v)])));
  const [done, setDone] = useState<string | null>(null);
  if (!intr) return null;
  const act = (action: string) => { setDone(action); onAnswer(intr, action === "edit" ? { action, args: vals } : { action }); };
  return (
    <div className="approval" role="group" aria-label="실행 승인 요청">
      <div className="approval-head"><Icon name="shield" size={18} /><b>실행 전 확인이 필요해요</b><span className="mono tool-name">{intr.metadata?.tool}</span></div>
      <p className="muted">{intr.message} 되돌릴 수 없는 처리라 승인해야 진행돼요.</p>
      <dl className="args">
        {Object.keys(args).map((k) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd>{edit ? <input value={vals[k]} onChange={(e) => setVals({ ...vals, [k]: e.target.value })} aria-label={k} /> : <span className="mono">{String(args[k])}</span>}</dd>
          </div>
        ))}
      </dl>
      {pending && !done ? (
        <div className="approval-actions">
          <button className="btn primary" onClick={() => act(edit ? "edit" : "approve")}><Icon name="check" size={16} />{edit ? "수정한 값으로 승인" : "승인"}</button>
          <button className="btn" onClick={() => setEdit(!edit)}><Icon name="edit" size={16} />{edit ? "수정 취소" : "값 수정"}</button>
          <button className="btn danger-ghost" onClick={() => act("reject")}><Icon name="x" size={16} />거절</button>
        </div>
      ) : (
        <div className="approval-done chip tone-muted">{done === "reject" ? "거절함" : done ? "승인함" : "처리됨"}</div>
      )}
    </div>
  );
}

function ErrorCard({ text, traceId, onRetry }: { text: string; traceId?: string; onRetry: () => void }) {
  return (
    <div className="err" role="alert">
      <Icon name="alert" size={18} />
      <div>
        <b>{text}</b>
        <p className="muted">잠시 후 다시 시도해 주세요. 계속되면 아래 추적 번호를 담당자에게 알려 주세요.</p>
        {traceId && <button className="trace mono" onClick={() => navigator.clipboard.writeText(traceId)} title="복사"><Icon name="copy" size={13} />{traceId}</button>}
      </div>
      <button className="btn" onClick={onRetry}><Icon name="refresh" size={16} />다시 시도</button>
    </div>
  );
}

function Composer({ busy, onSend, onStop, disabled, interrupt, example }: { busy: boolean; onSend: (t: string) => void; onStop: () => void; disabled: boolean; interrupt: boolean; example?: string }) {
  const [text, setText] = useState("");
  const ta = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { if (ta.current) { ta.current.style.height = "auto"; ta.current.style.height = `${Math.min(ta.current.scrollHeight, 160)}px`; } }, [text]);
  const submit = () => { if (!busy && text.trim()) { onSend(text); setText(""); } };
  return (
    <div className="composer">
      <div className="field">
        <label htmlFor="q" className="sr">질문</label>
        <textarea id="q" ref={ta} rows={1} value={text} disabled={disabled}
          placeholder={interrupt ? "위 승인 요청에 먼저 답해 주세요" : example ? `예: ${example}` : "질문을 입력해 주세요"}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }} />
        {busy
          ? <button className="btn send stop" onClick={onStop} aria-label="응답 중지"><Icon name="stop" size={16} /></button>
          : <button className="btn send" onClick={submit} disabled={!text.trim() || disabled} aria-label="보내기"><Icon name="send" size={18} /></button>}
      </div>
      <div className="hint"><span><kbd>Enter</kbd> 보내기 · <kbd>Shift</kbd>+<kbd>Enter</kbd> 줄바꿈</span><span><Icon name="lock" size={13} />개인정보는 자동으로 가려서 처리해요</span></div>
    </div>
  );
}

function Progress({ view }: { view: View }) {
  if (!view.steps.length) return <Empty icon="pulse" title="아직 실행한 단계가 없어요" sub="질문을 보내면 에이전트가 거치는 단계와 도구 호출이 여기에 순서대로 쌓여요." />;
  const tools = Object.values(view.tools);
  return (
    <div className="progress">
      {view.subagents.length > 0 && (
        <div className="group">
          <h3>담당 에이전트</h3>
          {view.subagents.map((s) => <div key={s.id} className="agent-row"><Icon name="branch" size={16} /><span className="mono">{s.name}</span><span className={`chip tone-${s.done ? "ok" : "info"}`}>{s.done ? "완료" : "작업 중"}</span></div>)}
        </div>
      )}
      <div className="group">
        <h3>단계</h3>
        <ol className="timeline">
          {view.steps.map((s, i) => (
            <li key={i} className={s.status}><span className="node">{s.status === "done" ? <Icon name="check" size={12} /> : <span className="spin sm" />}</span>{stepLabel(s.name)}<span className="mono dim">{s.name}</span></li>
          ))}
        </ol>
      </div>
      {tools.length > 0 && (
        <div className="group">
          <h3>도구 호출 <span className="num dim">{tools.length}</span></h3>
          {tools.map((t) => <div key={t.id} className="tool-mini"><Icon name="tool" size={14} /><span className="mono">{t.name}</span><span className={`chip tone-${t.status === "error" ? "danger" : t.status === "running" ? "info" : "ok"}`}>{t.status === "running" ? "실행 중" : t.status === "error" ? "실패" : "완료"}</span></div>)}
        </div>
      )}
    </div>
  );
}

function Plan({ view }: { view: View }) {
  if (!view.plan.length) return <Empty icon="layers" title="계획이 없는 실행이에요" sub="Plan & Execute · Supervisor 패턴에서는 에이전트가 세운 단계와 진행 상태가 여기에 보여요." />;
  const done = view.plan.filter((p) => p.status === "done").length;
  return (
    <div className="plan">
      <div className="plan-bar"><span>진행 <b className="num">{done}/{view.plan.length}</b></span><div className="bar"><i style={{ width: `${(done / view.plan.length) * 100}%` }} /></div></div>
      <ol>
        {view.plan.map((p, i) => (
          <li key={i} className={p.status}>
            <span className="pn num">{i + 1}</span>
            <div><b>{p.title}</b>{p.result && <p className="muted clamp">{p.result}</p>}</div>
            <span className={`chip tone-${p.status === "done" ? "ok" : p.status === "running" ? "info" : "muted"}`}>{p.status === "done" ? "완료" : p.status === "running" ? "진행 중" : "대기"}</span>
          </li>
        ))}
      </ol>
    </div>
  );
}

function Sources({ sources, focus }: { sources: Source[]; focus: number | null }) {
  const refs = useRef<Record<number, HTMLElement | null>>({});
  useEffect(() => { if (focus) refs.current[focus]?.scrollIntoView({ behavior: "smooth", block: "center" }); }, [focus]);
  if (!sources.length) return <Empty icon="doc" title="참고한 문서가 없어요" sub="문서를 검색해 답하면 근거 조각과 페이지가 여기에 붙어요. 답변 속 번호를 누르면 해당 근거로 이동해요." />;
  const max = Math.max(...sources.map((s) => s.score), 0.0001);
  return (
    <div className="sources">
      {sources.map((s) => (
        <article key={s.id} ref={(el) => { refs.current[s.n] = el; }} className={`src ${focus === s.n ? "focus" : ""}`}>
          <header><span className="sn num">{s.n}</span><b className="clamp1">{s.title}</b>{s.page != null && <span className="chip">p.{s.page}</span>}</header>
          <p className="clamp4">{s.text}</p>
          <footer><span className="dim">유사도</span><div className="bar sm"><i style={{ width: `${(s.score / max) * 100}%` }} /></div><span className="num dim">{s.score.toFixed(3)}</span></footer>
        </article>
      ))}
    </div>
  );
}

function RunMeta({ view }: { view: View }) {
  return (
    <div className="runmeta">
      <div><span className="dim">첫 토큰</span><b className="num">{view.firstTokenMs != null ? `${view.firstTokenMs}ms` : "-"}</b></div>
      <div><span className="dim">토큰 입력/출력</span><b className="num">{view.usage ? `${view.usage.inputTokens ?? 0}/${view.usage.outputTokens ?? 0}` : "-"}</b></div>
      <div className="trace-row"><span className="dim">trace</span>{view.traceId ? <button className="trace mono" onClick={() => navigator.clipboard.writeText(view.traceId!)} title="복사">{view.traceId.slice(0, 16)}…</button> : <b>-</b>}</div>
    </div>
  );
}

function Empty({ icon, title, sub }: { icon: string; title: string; sub: string }) {
  return <div className="empty"><span className="empty-ico"><Icon name={icon} size={22} /></span><b>{title}</b><p className="muted">{sub}</p></div>;
}
