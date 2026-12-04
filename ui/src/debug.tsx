// Debug window (/debug/): developer view of the main window's runs. Opened from the main window
// (Ctrl/Cmd+Shift+D) only when agent.yaml ui.debug_window is on. Reads the main window's events
// over BroadcastChannel; never calls the agent API itself (except /agent/info for branding).
import { Fragment, StrictMode, useEffect, useMemo, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { channelName, type DebugMsg, type DebugRun } from "./debugbus";
import { Icon, IconSprite } from "./icons";
import { applyBrand, initialTheme, store, type Info } from "./shared";
import "pretendard/dist/web/variable/pretendardvariable-dynamic-subset.css";
import "@fontsource/jetbrains-mono/400.css";
import "@fontsource/jetbrains-mono/600.css";
import "./styles.css";

const LF_DELAY_MS = 10_000; // Langfuse ingestion is async (worker -> ClickHouse); a few seconds after the run ends
const tab = new URLSearchParams(location.search).get("tab") ?? "";

type Span = { key: string; kind: "step" | "tool" | "llm"; name: string; desc: string; start: number; end?: number; args?: string; result?: string; failed?: boolean };
type Summary = {
  traceId?: string; status: "running" | "success" | "interrupt" | "cancelled" | "error"; total?: number; firstToken?: number;
  usage?: { model?: string; inputTokens?: number; outputTokens?: number }; spans: Span[]; error?: { message: string; code?: string; raw: string }; eventCount: number;
};

function summarize(run: DebugRun): Summary {
  const t0 = run.events[0]?.at ?? run.startedAt;
  const spans: Span[] = [];
  const open = new Map<string, Span>();
  const s: Summary = { status: "running", spans, eventCount: run.events.length };
  let llm: Span | undefined;
  for (const { at, e } of run.events) {
    const t = at - t0;
    switch (e.type) {
      case "RUN_STARTED": s.traceId = e.metadata?.trace_id ?? s.traceId; break;
      case "STEP_STARTED": { const sp: Span = { key: `s${spans.length}`, kind: "step", name: e.stepName, desc: "", start: t }; spans.push(sp); open.set(`step:${e.stepName}`, sp); break; }
      case "STEP_FINISHED": { const sp = open.get(`step:${e.stepName}`); if (sp) { sp.end = t; open.delete(`step:${e.stepName}`); } break; }
      case "TOOL_CALL_START": { const sp: Span = { key: e.toolCallId, kind: "tool", name: e.toolCallName, desc: "", start: t, args: "" }; spans.push(sp); open.set(e.toolCallId, sp); break; }
      case "TOOL_CALL_ARGS": { const sp = open.get(e.toolCallId) ?? spans.find((x) => x.key === e.toolCallId); if (sp) sp.args += e.delta; break; }
      case "TOOL_CALL_RESULT": { const sp = spans.find((x) => x.key === e.toolCallId); if (sp) { sp.end = t; sp.result = e.content; sp.failed = /^(도구 실행 실패|없는 도구|사용자가 실행을 거절)/.test(e.content); open.delete(e.toolCallId); } break; }
      case "TEXT_MESSAGE_START": llm = { key: `m${spans.length}`, kind: "llm", name: "answer", desc: "답변 스트리밍", start: t }; spans.push(llm); break;
      case "TEXT_MESSAGE_CONTENT": if (s.firstToken == null) s.firstToken = t; break;
      case "TEXT_MESSAGE_END": if (llm) llm.end = t; break;
      case "RUN_FINISHED":
        s.total = t; s.usage = e.usage?.[0];
        s.status = e.outcome?.type === "interrupt" ? "interrupt" : e.outcome?.type === "cancelled" ? "cancelled" : "success";
        break;
      case "RUN_ERROR": case "CLIENT_ERROR":
        s.total = t; s.status = "error"; s.traceId = e.metadata?.trace_id ?? s.traceId;
        s.error = { message: e.message, code: e.code, raw: JSON.stringify(e, null, 2) };
        break;
    }
  }
  for (const sp of spans) {
    if (sp.kind === "tool") { try { sp.desc = Object.entries(JSON.parse(sp.args || "{}")).map(([k, v]) => `${k}: ${typeof v === "string" ? v : JSON.stringify(v)}`).join(" · "); } catch { sp.desc = sp.args ?? ""; } }
    if (sp.end == null && s.status !== "running") { sp.end = s.total; if (s.status === "error") sp.failed = true; }
  }
  return s;
}

const fmt = (ms?: number) => (ms == null ? "-" : ms < 1000 ? `${Math.round(ms)}ms` : `${(ms / 1000).toFixed(1)}s`);
const pretty = (x?: string) => { if (!x) return ""; try { return JSON.stringify(JSON.parse(x), null, 2); } catch { return x; } };
const STATUS: Record<Summary["status"], [string, string]> = {
  running: ["실행 중", "info"], success: ["완료", "ok"], interrupt: ["승인 대기", "warn"], cancelled: ["취소됨", ""], error: ["오류", "danger"],
};

function Debug() {
  const [info, setInfo] = useState<Info | null>(null);
  const [runs, setRuns] = useState<DebugRun[]>([]);
  const [conn, setConn] = useState<"wait" | "live" | "gone" | "none">("wait");
  const [sel, setSel] = useState<string | null>(null);
  const [span, setSpan] = useState<string | null>(null);
  const [theme, setTheme] = useState(initialTheme);
  const [follow, setFollow] = useState(false);
  const [lfState, setLfState] = useState<{ msg: string; tone: string }>({ msg: "", tone: "" });
  const lfWin = useRef<Window | null>(null);
  const followRef = useRef(false);
  const runsRef = useRef<DebugRun[]>([]);
  runsRef.current = runs;
  followRef.current = follow;

  useEffect(() => { fetch("/agent/info").then((r) => r.json()).then((i: Info) => { setInfo(i); applyBrand(i); document.title = `디버그 · ${i.ui.brand ?? i.name}`; }).catch(() => setConn("none")); }, []);
  useEffect(() => { document.documentElement.dataset.theme = theme; }, [theme]);

  const lfUrl = (id?: string) => {
    const base = info?.ui.langfuse_url?.replace(/\/$/, ""), project = info?.ui.langfuse_project;
    return base && project && id ? `${base}/project/${encodeURIComponent(project)}/traces/${encodeURIComponent(id)}` : null;
  };
  const lfUrlRef = useRef(lfUrl);
  lfUrlRef.current = lfUrl;

  const moveLangfuse = (traceId?: string) => {
    const url = lfUrlRef.current(traceId);
    if (!url) return;
    if (!lfWin.current || lfWin.current.closed) { setLfState({ msg: "Langfuse 창이 닫혔어요. 다시 열어 주세요.", tone: "warn" }); return; }
    try { lfWin.current.location.href = url; setLfState({ msg: `trace ${traceId!.slice(0, 12)}… 로 옮겼어요 · ${new Date().toLocaleTimeString("ko-KR")}`, tone: "ok" }); }
    catch { setLfState({ msg: "Langfuse 창과 연결이 끊겼어요. 다시 열어 주세요.", tone: "warn" }); }
  };

  useEffect(() => {
    if (!info?.ui.debug_window || !tab) return;
    const ch = new BroadcastChannel(channelName(tab));
    const timer = setTimeout(() => setConn((c) => (c === "wait" ? "gone" : c)), 1500);
    ch.onmessage = ({ data }: MessageEvent<DebugMsg>) => {
      if (data.type === "snapshot") { setConn("live"); setRuns(data.runs); setSel((s) => s ?? data.runs.at(-1)?.runId ?? null); }
      if (data.type === "bye") setConn("gone");
      if (data.type === "event") {
        setConn("live");
        setRuns((rs) => {
          const i = rs.findIndex((r) => r.runId === data.runId);
          if (i < 0) return [...rs, { runId: data.runId, question: data.question, startedAt: data.ev.at, events: [data.ev] }].slice(-20);
          const copy = [...rs]; copy[i] = { ...copy[i], events: [...copy[i].events, data.ev] }; return copy;
        });
        if (data.ev.e.type === "RUN_STARTED") { setSel(data.runId); setSpan(null); }
        const end = ["RUN_FINISHED", "RUN_ERROR", "CLIENT_ERROR"].includes(data.ev.e.type);
        const tid = data.ev.e.metadata?.trace_id;
        if (end && followRef.current) {
          const known = runsRef.current.find((r) => r.runId === data.runId);
          const id = tid ?? (known && summarize(known).traceId);
          setLfState({ msg: "Langfuse 기록 정리 중이에요. 잠시 뒤 창을 옮겨요.", tone: "info" });
          setTimeout(() => moveLangfuse(id), LF_DELAY_MS);
        }
      }
    };
    ch.postMessage({ type: "hello" } satisfies DebugMsg);
    return () => { clearTimeout(timer); ch.close(); };
  }, [info]);

  const run = runs.find((r) => r.runId === sel);
  const sum = useMemo(() => (run ? summarize(run) : null), [run]);

  if (!info) return <div className="dbg-empty">{conn === "none" ? "에이전트 서버에 연결하지 못했어요." : "불러오는 중…"}</div>;
  if (!info.ui.debug_window) return <div className="dbg-empty"><Icon name="lock" size={22} /><b>디버그 창이 꺼져 있어요</b><p>agent.yaml 의 ui.debug_window 를 켠 환경에서만 열 수 있어요.</p></div>;

  const toggleFollow = () => {
    if (follow) { setFollow(false); setLfState({ msg: "", tone: "" }); return; }
    // Open inside the click (user activation) so popup blockers allow it; later runs only move it.
    const url = lfUrl(sum?.traceId) ?? "about:blank";
    const w = window.open(url, "wl-langfuse");
    if (!w) { setLfState({ msg: "팝업이 막혔어요. 이 사이트의 팝업을 허용한 뒤 다시 켜 주세요.", tone: "danger" }); return; }
    lfWin.current = w;
    setFollow(true);
    setLfState({ msg: sum?.traceId ? `trace ${sum.traceId.slice(0, 12)}… 를 열었어요` : "창을 열어 뒀어요. 다음 답변부터 따라가요.", tone: "ok" });
  };
  const showSelected = () => {
    const url = lfUrl(sum?.traceId);
    if (!url) return;
    if (follow && lfWin.current && !lfWin.current.closed) moveLangfuse(sum!.traceId);
    else { const w = window.open(url, "wl-langfuse"); if (w) lfWin.current = w; }
  };
  const total = sum?.total ?? (run ? Math.max(...run.events.map((x) => x.at)) - run.startedAt : 0);
  const scale = Math.max(total, 1);
  const selSpan = sum?.spans.find((s) => s.key === span) ?? sum?.spans.find((s) => s.kind === "tool");
  const lfReady = !!(info.ui.langfuse_url && info.ui.langfuse_project);

  return (
    <div className="dbg">
      <header className="dtop">
        <span className="tag"><Icon name="bug" size={14} />디버그</span><b>{info.ui.brand ?? info.name}</b><span className="chip warn">{info.env}</span>
        <span className="chip line mono">{info.pattern}</span>
        <span className="spacer" />
        {conn === "live" ? <span className="chip ok"><Icon name="radio" size={14} />메인 창과 연결됨 · 실시간</span>
          : conn === "wait" ? <span className="chip info"><i className="dot live" />메인 창 찾는 중</span>
          : <span className="chip warn"><Icon name="wifioff" size={14} />메인 창 연결 끊김 · 기록은 남아 있어요</span>}
        <button className="btn ghost icon" onClick={() => { const t = theme === "dark" ? "light" : "dark"; setTheme(t); store.set("wl-theme", t); }} aria-label="테마 전환"><Icon name={theme === "dark" ? "sun" : "moon"} /></button>
      </header>
      <div className="dbody">
        <nav className="pane l" aria-label="질문별 실행">
          <div className="ph"><Icon name="layers" size={14} />질문별 실행<span className="r">{runs.length}건</span></div>
          {!runs.length && <p className="pane-empty">{conn === "gone" ? "메인 창을 찾지 못했어요. 메인 창에서 Ctrl/⌘+Shift+D 로 다시 열어 주세요." : "메인 창에서 질문을 보내면 여기에 쌓여요."}</p>}
          <ol className="turns">
            {[...runs].reverse().map((r) => {
              const s = summarize(r); const [label, tone] = STATUS[s.status];
              return (
                <li key={r.runId}><button className={r.runId === sel ? "on" : ""} onClick={() => { setSel(r.runId); setSpan(null); }}>
                  <b>{r.question}</b><span className={`chip ${tone}`}>{label}</span>
                  <small className="mono">{new Date(r.startedAt).toLocaleTimeString("ko-KR")} · {fmt(s.total)}</small><small className="mono">{s.eventCount} ev</small>
                </button></li>
              );
            })}
          </ol>
        </nav>

        <main className="pane c">
          {!run || !sum ? <div className="pane-empty">왼쪽에서 질문을 고르면 실행 과정을 보여 줘요.</div> : <>
            <div className="rh"><div><h1>{run.question}</h1><div className="ids"><span className="chip line mono">run {run.runId.slice(0, 8)}…</span><span className="chip line mono">{new Date(run.startedAt).toLocaleTimeString("ko-KR")}</span></div></div>
              <span className={`r chip ${STATUS[sum.status][1]}`}>{STATUS[sum.status][0]}</span></div>
            <div className="kpis">
              <div><span>총 시간</span><b className="num">{fmt(sum.total)}</b></div>
              <div><span>첫 토큰</span><b className="num">{fmt(sum.firstToken)}</b></div>
              <div><span>토큰 입력 / 출력</span><b className="num">{sum.usage ? `${(sum.usage.inputTokens ?? 0).toLocaleString()} / ${(sum.usage.outputTokens ?? 0).toLocaleString()}` : "-"}</b></div>
              <div><span>도구 호출</span><b className="num">{sum.spans.filter((s) => s.kind === "tool").length}건</b></div>
            </div>
            <div className="wf" role="table" aria-label="실행 타임라인">
              <div className="axis" role="row"><span>단계 · 도구 · 답변</span><span className="tk">{[0, .25, .5, .75, 1].map((f) => <span key={f}>{fmt(scale * f)}</span>)}</span><span /></div>
              {sum.spans.map((s) => (
                <button key={s.key} role="row" className={`wr ${selSpan?.key === s.key ? "sel" : ""}`} onClick={() => setSpan(s.key)}>
                  <span className={`nm ${s.kind !== "step" ? "sub" : ""}`}><span className={`k ${s.kind}`}>{s.kind === "step" ? "STEP" : s.kind === "tool" ? "TOOL" : "LLM"}</span><span className="mono strong">{s.name}</span><span className="dim ell">{s.desc}</span></span>
                  <span className="tr"><span className={`bar ${s.kind} ${s.failed ? "fail" : ""} ${s.end == null ? "open" : ""}`} style={{ left: `${(s.start / scale) * 100}%`, width: `max(3px, ${(((s.end ?? total) - s.start) / scale) * 100}%)` }}>
                    {s.kind === "llm" && sum.firstToken != null && <span className="ft" style={{ left: `${Math.max(0, ((sum.firstToken - s.start) / Math.max((s.end ?? total) - s.start, 1)) * 100)}%` }} />}</span></span>
                  <span className="ms mono">{s.end == null ? "…" : fmt(s.end - s.start)}</span>
                </button>
              ))}
              {!sum.spans.length && <div className="pane-empty">아직 단계 이벤트가 없어요.</div>}
            </div>
            {selSpan?.kind === "tool" && (
              <div className="io">
                <section><h2><Icon name="tool" size={14} />입력 · <span className="mono">{selSpan.name}</span><span className="r"><button className="btn sm" onClick={() => navigator.clipboard.writeText(pretty(selSpan.args))}><Icon name="copy" size={14} />복사</button></span></h2><pre>{pretty(selSpan.args) || "-"}</pre></section>
                <section><h2><Icon name="doc" size={14} />결과<span className="r mono dim">{selSpan.end != null ? fmt(selSpan.end - selSpan.start) : "실행 중"}</span></h2><pre>{pretty(selSpan.result) || "결과를 기다리는 중이에요."}</pre></section>
              </div>
            )}
          </>}
        </main>

        <aside className="pane r" aria-label="trace 와 오류">
          <section className="card">
            <h2><Icon name="pulse" size={14} />Trace<span className="r"><button className="btn sm" disabled={!sum?.traceId} onClick={() => navigator.clipboard.writeText(sum!.traceId!)}><Icon name="copy" size={14} />trace_id 복사</button></span></h2>
            <dl><dt>trace_id</dt><dd className="mono">{sum?.traceId ?? "-"}</dd><dt>run_id</dt><dd className="mono">{run?.runId ?? "-"}</dd><dt>모델</dt><dd className="mono">{sum?.usage?.model || "-"}</dd><dt>환경</dt><dd>{info.env}</dd></dl>
          </section>
          <section className={`card lf ${follow ? "on" : ""}`}>
            <h2><Icon name="ext" size={14} />Langfuse 따라가기
              {lfReady && <span className="r"><button className={`tg ${follow ? "on" : ""}`} role="switch" aria-checked={follow} aria-label="Langfuse 따라가기" onClick={toggleFollow} /></span>}</h2>
            <div className="bd">
              {!lfReady ? <span>Langfuse 주소가 설정되지 않았어요. <span className="mono">ui.langfuse_url</span>·<span className="mono">ui.langfuse_project</span> 를 넣으면 켤 수 있어요.</span>
                : follow ? <span>답이 끝나고 기록이 정리되면 <span className="mono">wl-langfuse</span> 창을 그 질문의 trace 로 옮겨요.</span>
                : <span>켜면 Langfuse 창을 하나 열고, 질문마다 그 창을 최신 trace 로 옮겨요. 로그인은 그 창에서 한 번만 하면 돼요.</span>}
              {lfState.msg && <span className={`chip ${lfState.tone}`} style={{ whiteSpace: "normal", height: "auto", padding: "3px 8px" }}>{lfState.msg}</span>}
              {lfReady && <button className="btn" style={{ justifySelf: "start" }} disabled={!sum?.traceId} onClick={showSelected}><Icon name="ext" size={14} />{follow && lfWin.current && !lfWin.current.closed ? "선택한 질문의 trace 로 이동" : "Langfuse 창 열기"}</button>}
              {lfReady && !sum?.traceId && run && <span className="dim">이 실행에는 trace_id 가 없어요(추적이 꺼져 있거나 서버 전에 실패).</span>}
            </div>
          </section>
          {sum?.error ? (
            <section className="card errc"><h2><Icon name="alert" size={14} />오류 상세</h2>
              <dl><dt>메시지</dt><dd className="wrap">{sum.error.message}</dd><dt>코드</dt><dd className="mono">{sum.error.code ?? "-"}</dd><dt>trace_id</dt><dd className="mono">{sum.traceId ?? "-"}</dd></dl>
              <pre>{sum.error.raw}</pre></section>
          ) : run && (
            <section className="card ev"><h2><Icon name="cpu" size={14} />받은 이벤트<span className="r dim num">{run.events.length}</span></h2>
              <dl>{Object.entries(run.events.reduce<Record<string, number>>((a, { e }) => ({ ...a, [e.type]: (a[e.type] ?? 0) + 1 }), {})).slice(0, 12).map(([k, n]) => <Fragment key={k}><dt className="mono">{k}</dt><dd className="num">{n}</dd></Fragment>)}</dl></section>
          )}
        </aside>
      </div>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<StrictMode><IconSprite /><Debug /></StrictMode>);
