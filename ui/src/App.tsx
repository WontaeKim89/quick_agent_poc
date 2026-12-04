import { useCallback, useEffect, useMemo, useReducer, useRef, useState } from "react";
import { cancelRun, emptyView, reduce, runAgent, sendFeedback, type Interrupt, type Item, type Run, type RunStatus, type View } from "./agui";
import { createDebugBus } from "./debugbus";
import { Icon, IconSprite } from "./icons";
import { Markdown } from "./md";
import { applyBrand, initialTheme, store, type Info } from "./shared";

type Action = { type: "event"; e: any } | { type: "user"; id: string; text: string } | { type: "status"; s: RunStatus } | { type: "reset" } | { type: "error"; text: string };

function viewReducer(v: View, a: Action): View {
  switch (a.type) {
    case "event": return reduce(v, a.e);
    case "user": return { ...v, items: [...v.items, { kind: "user", id: a.id, text: a.text }], status: "running" };
    case "status": return { ...v, status: a.s };
    case "error": return { ...v, status: "error", items: [...v.items, { kind: "error", id: crypto.randomUUID(), text: a.text }] };
    case "reset": return emptyView;
  }
}

const newThread = () => `th-${crypto.randomUUID().slice(0, 8)}`;

export default function App() {
  const [info, setInfo] = useState<Info | null>(null);
  const [infoError, setInfoError] = useState(false);
  const [view, dispatch] = useReducer(viewReducer, emptyView);
  const [thread, setThread] = useState(newThread);
  const [theme, setTheme] = useState(initialTheme);
  const [toast, setToast] = useState("");
  const abort = useRef<AbortController | null>(null);
  const scroller = useRef<HTMLDivElement>(null);
  const runIdRef = useRef<string | undefined>(undefined);
  const brand = info?.ui.brand ?? info?.name ?? "";
  const brandRef = useRef(brand);
  brandRef.current = brand;
  const debugOn = !!info?.ui.debug_window;
  const bus = useMemo(() => (debugOn && "BroadcastChannel" in window ? createDebugBus(() => brandRef.current) : null), [debugOn]);

  useEffect(() => {
    fetch("/agent/info").then((r) => r.json()).then(setInfo).catch(() => setInfoError(true));
  }, []);

  useEffect(() => { applyBrand(info); if (info) document.title = brand; }, [info, brand]);
  useEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);
  useEffect(() => { scroller.current?.scrollTo({ top: scroller.current.scrollHeight, behavior: "smooth" }); }, [view.items, view.runs]);
  useEffect(() => { if (!toast) return; const t = setTimeout(() => setToast(""), 4000); return () => clearTimeout(t); }, [toast]);

  const openDebug = useCallback(() => {
    if (bus && !bus.open()) setToast("팝업이 막혔어요. 이 사이트의 팝업을 허용하면 디버그 창이 열려요.");
  }, [bus]);

  // Hidden shortcut: Ctrl/Cmd+Shift+D. Not registered at all when the debug window is off.
  useEffect(() => {
    if (!bus) return;
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.shiftKey && e.key.toLowerCase() === "d") { e.preventDefault(); openDebug(); }
    };
    addEventListener("keydown", onKey);
    return () => removeEventListener("keydown", onKey);
  }, [bus, openDebug]);

  const busy = view.status === "running" || view.status === "reconnecting";

  // The client picks the run id, so "stop" works even before RUN_STARTED arrives.
  const current = useRef<{ id: string; stopRequested: boolean } | null>(null);
  const start = useCallback(async (args: Parameters<typeof runAgent>[0]) => {
    abort.current = new AbortController();
    const runId = crypto.randomUUID();
    current.current = { id: runId, stopRequested: false };
    const onEvent = (e: any) => {
      if (e.type === "RUN_STARTED") {
        runIdRef.current = e.runId;
        if (current.current?.stopRequested) cancelRun(e.runId); // stop pressed before the run was registered
      }
      bus?.publish(runIdRef.current, e);
      dispatch({ type: "event", e });
    };
    try {
      await runAgent({ ...args, runId }, onEvent, abort.current.signal, (s) => dispatch({ type: "status", s }));
    } catch (err) {
      if (!abort.current.signal.aborted) {
        bus?.publish(runIdRef.current, { type: "CLIENT_ERROR", message: (err as Error).message });
        dispatch({ type: "error", text: (err as Error).message });
      }
    }
  }, [bus]);

  const send = (text: string) => {
    const t = text.trim();
    if (!t || busy) return;
    const id = crypto.randomUUID();
    bus?.ask(t);
    dispatch({ type: "user", id, text: t });
    start({ threadId: thread, message: { id, text: t } });
  };
  const lastQuestion = () => [...view.items].reverse().find((x) => x.kind === "user") as Extract<Item, { kind: "user" }> | undefined;
  const retry = () => { const u = lastQuestion(); if (u) send(u.text); };
  const stop = () => {
    if (!current.current) return;
    current.current.stopRequested = true;
    cancelRun(current.current.id);
  };
  const answer = (intr: Interrupt, payload: { action: string; args?: Record<string, unknown> }) => {
    dispatch({ type: "status", s: "running" });
    start({ threadId: thread, resume: [{ interrupt_id: intr.id, status: "resolved", payload }] });
  };
  const reset = () => { abort.current?.abort(); dispatch({ type: "reset" }); setThread(newThread()); };
  const toggleTheme = () => { const t = theme === "dark" ? "light" : "dark"; setTheme(t); store.set("wl-theme", t); };

  const lastItem = view.items[view.items.length - 1];
  const empty = !view.items.length && !infoError;

  return (
    <div className="app">
      <IconSprite />
      <header className="top">
        <div className="brand">
          <span className="mark" aria-hidden="true">{brand.slice(0, 1)}</span>
          {info ? <b>{brand}</b> : <span className="sk" style={{ width: 140, height: 14 }} />}
          <small>{info?.description ?? ""}</small>
        </div>
        <span className="spacer" />
        <StatusChip status={view.status} hidden={empty} />
        <button className="btn ghost" onClick={reset}><Icon name="plus" /><span className="hide-sm">새 대화</span></button>
        <button className="btn ghost icon" onClick={toggleTheme} aria-label={theme === "dark" ? "라이트 모드로 전환" : "다크 모드로 전환"}><Icon name={theme === "dark" ? "sun" : "moon"} /></button>
        {bus && <button className="dbg-btn" onClick={openDebug} title="디버그 창 (Ctrl/⌘+Shift+D)" aria-label="디버그 창 열기"><Icon name="bug" size={14} /></button>}
      </header>

      <div className={`banner ${view.status === "reconnecting" ? "on" : ""}`} role="status">
        {view.status === "reconnecting" && <><Icon name="wifioff" /><b>연결이 잠시 끊겼어요</b><span>다시 연결하면 받던 답변을 이어서 보여 드려요 · 받은 내용은 그대로 있어요</span><span className="spin warn" /></>}
      </div>

      <main className="scroll" ref={scroller} aria-label="대화">
        <div className="thread">
          {infoError && <ErrorCard title="에이전트 서버에 연결하지 못했어요" text="잠시 후 다시 시도해 주세요. 계속되면 관리자에게 알려 주세요." onRetry={() => location.reload()} />}
          {empty && <Welcome info={info} onPick={send} busy={busy} />}
          {view.items.map((it) => (
            <Row key={it.id} item={it} view={view} info={info} brand={brand} onAnswer={answer} onRetry={retry}
              onFeedback={(runId, score) => sendFeedback(thread, runId, score)} />
          ))}
          {busy && lastItem?.kind === "user" && <Pending brand={brand} />}
        </div>
      </main>

      {!empty && (
        <footer className="composer">
          <Composer busy={busy} onSend={send} onStop={stop} locked={!info || view.status === "interrupt"} interrupt={view.status === "interrupt"} example={info?.ui.suggestions?.[0]} />
        </footer>
      )}
      {toast && <div className="toast" role="status">{toast}</div>}
    </div>
  );
}

function StatusChip({ status, hidden }: { status: RunStatus; hidden: boolean }) {
  if (hidden || status === "idle") return null;
  const map: Record<Exclude<RunStatus, "idle">, [string, string, boolean]> = {
    running: ["답변 중", "info", true], reconnecting: ["다시 연결 중", "warn", true],
    interrupt: ["확인 필요", "warn", false], error: ["다시 시도 필요", "danger", false], cancelled: ["중지됨", "", false],
  };
  const [label, tone, live] = map[status];
  return <span className={`chip ${tone}`} role="status"><i className={`dot ${live ? "live" : ""}`} />{label}</span>;
}

function Welcome({ info, onPick, busy }: { info: Info | null; onPick: (t: string) => void; busy: boolean }) {
  if (!info) return (
    <div className="welcome" aria-busy="true">
      <div className="welcome-main"><span className="sk" style={{ height: 44, width: 280 }} /><span className="sk" style={{ height: 46, marginTop: 18 }} />
        <div className="sugs" style={{ marginTop: 18 }}>{[0, 1, 2, 3].map((i) => <span key={i} className="sk" style={{ height: 46 }} />)}</div></div>
      <span className="sk" style={{ height: 260 }} />
    </div>
  );
  const f = info.features ?? {};
  const name = info.ui.brand ?? info.name;
  return (
    <div className="welcome">
      <div className="welcome-main">
        <div className="hd"><span className="mark lg" aria-hidden="true">{name.slice(0, 1)}</span><div><h1>{name}</h1><p className="lead">{info.ui.greeting ?? info.description}</p></div></div>
        <Composer busy={busy} onSend={onPick} onStop={() => {}} locked={false} interrupt={false} example={info.ui.suggestions?.[0]} autoFocus />
        {!!info.ui.suggestions?.length && <>
          <h2 className="sectl">자주 묻는 질문</h2>
          <div className="sugs">
            {info.ui.suggestions.map((s) => (
              <button key={s} className="sug" onClick={() => onPick(s)}><span className="si"><Icon name="search" size={14} /></span><span>{s}</span><Icon name="chevron" size={14} className="go" /></button>
            ))}
          </div>
        </>}
      </div>
      <section className="caps" aria-label="이 도우미가 하는 일">
        <h2>이 도우미가 하는 일</h2>
        <Cap on={!!f.knowledge} icon="doc" title="근거 문서 첨부" text={f.knowledge ? "답변마다 근거가 된 문서와 페이지를 붙여요" : "이 도우미는 문서 검색을 쓰지 않아요"} />
        <Cap on icon="search" title="필요한 정보 조회" text="질문에 맞는 조회를 골라 직접 확인해요" />
        <Cap on={!!f.approval} icon="shield" title="승인 후 처리" text={f.approval ? "되돌릴 수 없는 일은 먼저 확인을 받아요" : "확인이 필요한 처리가 없어요"} />
        {f.pii && <Cap on icon="lock" title="개인정보 마스킹" text="전화·카드·주민번호는 보내기 전에 가려요" />}
      </section>
    </div>
  );
}

function Cap({ on, icon, title, text }: { on: boolean; icon: string; title: string; text: string }) {
  return <div className={on ? "" : "off"}><span className="ci"><Icon name={icon} size={14} /></span><span><b>{title}</b><p>{text}</p></span></div>;
}

function Pending({ brand }: { brand: string }) {
  return (
    <article className="answer"><div className="main">
      <header><span className="mark" aria-hidden="true">{brand.slice(0, 1)}</span><b>{brand}</b><span className="r"><span className="chip info"><i className="dot live" />질문을 확인하고 있어요</span></span></header>
      <Progress steps={[["질문 이해", "run"], ["답변 작성", "wait"]]} />
      <div className="md"><span className="sk" style={{ width: "62%" }} /><span className="sk" style={{ width: "44%", marginTop: 10 }} /></div>
    </div></article>
  );
}

function Row({ item, view, info, brand, onAnswer, onFeedback, onRetry }: {
  item: Item; view: View; info: Info | null; brand: string; onAnswer: (i: Interrupt, p: any) => void;
  onFeedback: (runId: string, s: 1 | -1) => void; onRetry: () => void;
}) {
  switch (item.kind) {
    case "user": return <div className="msg user"><span className="who">나</span><div className="bubble">{item.text}</div></div>;
    case "run": return <RunCard run={view.runs[item.id]} view={view} info={info} brand={brand} live={view.runId === item.id && (view.status === "running" || view.status === "reconnecting")}
      reconnecting={view.runId === item.id && view.status === "reconnecting"} onFeedback={(s) => onFeedback(item.id, s)} onRetry={onRetry} />;
    case "approval":
      // the card keeps its own request: a resumed run clears view.interrupts
      return <ApprovalCard intr={item.intr} info={info} pending={view.status === "interrupt" && view.interrupts.some((i) => i.id === item.id)} onAnswer={onAnswer} />;
    case "error": return <ErrorCard title="답변을 만들지 못했어요" text={/^연결이 끊겨/.test(item.text) ? `${item.text} 질문은 그대로 있으니 다시 시도해 주세요.` : "잠시 후 다시 시도해 주세요. 질문은 그대로 있어요."} onRetry={onRetry} />;
  }
}

type Step = [string, "done" | "run" | "wait" | "stop" | "fail"];

function Progress({ steps }: { steps: Step[] }) {
  return (
    <ol className="prog" aria-label="진행 단계">
      {steps.map(([t, s], i) => (
        <li key={t} className={`st ${s}`}>{i > 0 && <span className={`ln ${s !== "wait" ? "done" : ""}`} aria-hidden="true" />}
          <span className="nd" aria-hidden="true">{s === "done" && <Icon name="check" size={10} />}{s === "stop" && <Icon name="stop" size={10} />}{s === "fail" && <Icon name="x" size={10} />}</span>
          {t}<span className="sr">{s === "done" ? " 완료" : s === "run" ? " 진행 중" : s === "wait" ? " 대기" : s === "stop" ? " 중지" : " 실패"}</span></li>
      ))}
    </ol>
  );
}

function RunCard({ run, view, info, brand, live, reconnecting, onFeedback, onRetry }: {
  run?: Run; view: View; info: Info | null; brand: string; live: boolean; reconnecting: boolean; onFeedback: (s: 1 | -1) => void; onRetry: () => void;
}) {
  const [rated, setRated] = useState<1 | -1 | null>(null);
  const [copied, setCopied] = useState(false);
  const [focus, setFocus] = useState<number | null>(null);
  if (!run) return null;
  // An approval-only run (tool proposal, no text) is shown by its approval card.
  if (!run.text && !live && run.outcome !== "cancelled") return null;
  const labels = info?.ui.tool_labels ?? {};
  const tools = run.tools.map((id) => view.tools[id]).filter(Boolean);
  const lookup = info?.features?.knowledge ? "문서 찾기" : "정보 조회";
  const stopped = run.outcome === "cancelled", failed = run.outcome === "error";
  const doneOk = run.outcome === "success" || run.outcome === "interrupt";
  const order = ["understand", "lookup", "write", "done"];
  const at = order.indexOf(run.phase);
  const state = (i: number): Step[1] => (at > i || doneOk ? "done" : at === i ? (stopped ? "stop" : failed ? "fail" : "run") : "wait");
  const steps: Step[] = [["질문 이해", state(0)], ...(tools.length || run.phase === "lookup" ? [[tools.length > 1 && live ? `${lookup} ${tools.filter((t) => t.status !== "running").length}/${tools.length}` : lookup, state(1)] as Step] : []), ["답변 작성", state(2)]];
  const running = tools.find((t) => t.status === "running");
  const chip = reconnecting ? <span className="chip warn"><Icon name="wifioff" size={14} />잠시 멈춤</span>
    : live ? <span className="chip info"><i className="dot live" />{run.phase === "write" ? "답변을 쓰고 있어요" : running ? `${labels[running.name] ?? "정보 조회"} 중` : "질문을 확인하고 있어요"}</span>
    : stopped ? <span className="chip"><Icon name="stop" size={14} />중지됨</span> : null;
  const hasAside = run.sources.length > 0 || tools.length > 0 || run.plan.length > 0;
  return (
    <>
      <article className={`answer ${stopped ? "dimmed" : ""} ${hasAside ? "" : "solo"}`} aria-busy={live}>
        <div className="main">
          <header><span className="mark" aria-hidden="true">{brand.slice(0, 1)}</span><b>{brand}</b><span className="r">{chip}</span></header>
          {!doneOk && <Progress steps={steps} />}
          <div className="md">
            {run.text ? <Markdown text={run.text} onCite={setFocus} /> : live ? <><span className="sk" style={{ width: "62%" }} /><span className="sk" style={{ width: "44%", marginTop: 10 }} /></> : <p className="muted">답변을 받기 전에 멈췄어요.</p>}
            {live && run.text && <span className="caret" aria-hidden="true" />}
          </div>
          {doneOk && run.text && (
            <footer>
              <button className={`btn sm ${rated === 1 ? "on" : ""}`} onClick={() => { setRated(1); onFeedback(1); }} aria-label="도움이 됐어요"><Icon name="up" size={14} /></button>
              <button className={`btn sm ${rated === -1 ? "on" : ""}`} onClick={() => { setRated(-1); onFeedback(-1); }} aria-label="도움이 안 됐어요"><Icon name="down" size={14} /></button>
              <button className="btn sm" onClick={() => { navigator.clipboard.writeText(run.text); setCopied(true); setTimeout(() => setCopied(false), 1500); }}>
                <Icon name={copied ? "check" : "copy"} size={14} />{copied ? "복사됨" : "복사"}
              </button>
              <span className="r">AI 답변은 원문과 다를 수 있어요. 중요한 결정 전엔 원문을 확인해 주세요</span>
            </footer>
          )}
        </div>
        {hasAside && (
          <aside aria-label="근거와 확인한 정보">
            {run.sources.length > 0 && <>
              <h3><Icon name="doc" size={14} />근거 문서<span className="r">{run.sources.length}건</span></h3>
              <div className="srcs capped">
                {run.sources.map((s) => (
                  <button key={s.id} className={`src ${focus === s.n ? "focus" : ""}`} onClick={() => setFocus(focus === s.n ? null : s.n)} aria-expanded={focus === s.n}>
                    <span className="sn">{s.n}</span><span className="st-txt"><b>{s.title}</b>{s.page != null && <small>p.{s.page}</small>}</span><Icon name="chevron" size={14} className="go" />
                    {focus === s.n && <p>{s.text}</p>}
                  </button>
                ))}
              </div>
            </>}
            {tools.length > 0 && <>
              <h3><Icon name="check" size={14} />확인한 정보<span className="r">{tools.length}건</span></h3>
              <div className="srcs">
                {tools.map((t) => (
                  <div key={t.id} className={`did ${t.status}`}>
                    <span className="di">{t.status === "running" ? <span className="spin" /> : <Icon name={t.status === "error" ? "alert" : "check"} size={14} />}</span>
                    <b>{labels[t.name] ?? "정보 조회"}</b>
                    {t.status === "running" ? <span className="chip info">조회 중</span> : t.status === "error" ? <span className="chip danger">실패</span> : null}
                  </div>
                ))}
              </div>
            </>}
            {run.plan.length > 0 && <>
              <h3><Icon name="layers" size={14} />계획<span className="r">{run.plan.filter((p) => p.status === "done").length}/{run.plan.length}</span></h3>
              <ol className="srcs plan">{run.plan.map((p, i) => <li key={i} className={`did ${p.status === "done" ? "done" : p.status === "running" ? "running" : "wait"}`}><span className="di">{p.status === "done" ? <Icon name="check" size={14} /> : p.status === "running" ? <span className="spin" /> : <span className="num">{i + 1}</span>}</span><b>{p.title}</b></li>)}</ol>
            </>}
          </aside>
        )}
      </article>
      {stopped && (
        <div className="stopped"><Icon name="stop" size={14} />응답을 중지했어요 · 받은 내용까지만 남겨 뒀어요
          <span className="r"><button className="btn" onClick={onRetry}><Icon name="refresh" size={14} />다시 답변 받기</button></span></div>
      )}
    </>
  );
}

function ApprovalCard({ intr, info, pending, onAnswer }: { intr?: Interrupt; info: Info | null; pending: boolean; onAnswer: (i: Interrupt, p: any) => void }) {
  const args = (intr?.metadata?.args ?? {}) as Record<string, unknown>;
  const [edit, setEdit] = useState(false);
  const [vals, setVals] = useState<Record<string, string>>(() => Object.fromEntries(Object.entries(args).map(([k, v]) => [k, String(v)])));
  const [done, setDone] = useState<string | null>(null);
  if (!intr) return null;
  const fl = info?.ui.field_labels ?? {};
  const action = info?.ui.tool_labels?.[intr.metadata?.tool ?? ""] ?? "이 처리";
  const act = (a: string) => { setDone(a); onAnswer(intr, a === "edit" ? { action: a, args: vals } : { action: a }); };
  return (
    <section className="approval" role="group" aria-label="실행 승인 요청">
      <header><Icon name="shield" size={18} /><b>{action} 전에 확인해 주세요</b><span className="r"><span className="chip danger"><Icon name="alert" size={14} />되돌릴 수 없음</span></span></header>
      <p className="desc">승인해야 진행되고, 진행하면 이 화면에서 취소할 수 없어요.</p>
      {Object.keys(args).length > 0 && (
        <dl className="kv">
          {Object.keys(args).map((k) => (
            <div key={k}><dt>{fl[k] ?? k}</dt>
              <dd>{edit ? <input value={vals[k]} onChange={(e) => setVals({ ...vals, [k]: e.target.value })} aria-label={fl[k] ?? k} /> : String(args[k]) || <span className="muted">입력 안 함</span>}</dd></div>
          ))}
        </dl>
      )}
      {pending && !done ? (
        <div className="acts">
          <button className="btn primary" onClick={() => act(edit ? "edit" : "approve")}><Icon name="check" size={14} />{edit ? "고친 내용으로 승인" : "승인"}</button>
          <button className="btn" onClick={() => setEdit(!edit)}><Icon name="edit" size={14} />{edit ? "고치기 취소" : "내용 고치기"}</button>
          <button className="btn danger" onClick={() => act("reject")}><Icon name="x" size={14} />거절</button>
          <span className="note"><Icon name="clock" size={14} />답하기 전까지 처리를 멈춰 둬요</span>
        </div>
      ) : (
        <div className="acts"><span className={`chip ${done === "reject" ? "" : "ok"}`}>{done === "reject" ? "거절했어요" : done ? "승인했어요" : "처리됐어요"}</span></div>
      )}
    </section>
  );
}

function ErrorCard({ title, text, onRetry }: { title: string; text: string; onRetry: () => void }) {
  return (
    <section className="err" role="alert">
      <span className="ico"><Icon name="alert" size={18} /></span>
      <div><b>{title}</b><p>{text}</p></div>
      <button className="btn primary" onClick={onRetry}><Icon name="refresh" size={14} />다시 시도</button>
    </section>
  );
}

function Composer({ busy, onSend, onStop, locked, interrupt, example, autoFocus }: { busy: boolean; onSend: (t: string) => void; onStop: () => void; locked: boolean; interrupt: boolean; example?: string; autoFocus?: boolean }) {
  const [text, setText] = useState("");
  const ta = useRef<HTMLTextAreaElement>(null);
  useEffect(() => { if (ta.current) { ta.current.style.height = "auto"; ta.current.style.height = `${Math.min(ta.current.scrollHeight, 160)}px`; } }, [text]);
  const submit = () => { if (!busy && text.trim()) { onSend(text); setText(""); } };
  return (
    <>
      <div className={`field ${locked ? "locked" : ""}`}>
        <Icon name="search" size={14} className="dim" />
        <label htmlFor="q" className="sr">질문</label>
        <textarea id="q" ref={ta} rows={1} value={text} disabled={locked} autoFocus={autoFocus}
          placeholder={interrupt ? "위 확인 요청에 먼저 답해 주세요" : example ? `예: ${example}` : "질문을 입력해 주세요"}
          onChange={(e) => setText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); submit(); } }} />
        {busy
          ? <button className="send stop" onClick={onStop} aria-label="응답 중지"><Icon name="stop" size={14} /></button>
          : <button className="send" onClick={submit} disabled={!text.trim() || locked} aria-label="보내기"><Icon name="send" size={16} /></button>}
      </div>
      <div className="hint"><span><kbd>Enter</kbd> 보내기 · <kbd>Shift</kbd>+<kbd>Enter</kbd> 줄바꿈</span><span><Icon name="lock" size={13} />개인정보는 자동으로 가려서 처리해요</span></div>
    </>
  );
}
