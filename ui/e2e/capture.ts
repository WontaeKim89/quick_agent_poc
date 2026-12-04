// Staging screen capture for the chat window, the debug window (/debug/) and the Langfuse window.
// Runs against the real staging app (real model, real index). The CI job hands over an
// authenticated Playwright context (Easy Auth service token, Langfuse already signed in).
// Error and reconnect are reproduced by intercepting the network (page.route), nothing else is faked.
import type { BrowserContext, Page } from "playwright";
import fs from "node:fs";
import path from "node:path";

// Contract with the CI capture job (infra): default export, authenticated ctx (1440x900, ko-KR, Bearer + Langfuse session).
export type CaptureEnv = { BASE_URL: string; LANGFUSE_URL: string; LANGFUSE_PROJECT: string; OUT_DIR: string; TRACE_ID: string };
type Env = { baseUrl: string; outDir: string };
type Shot = { file: string; title: string; ok: boolean; note?: string };

const VIEW = { width: 1440, height: 900 };
const Q = {
  doc: "약관에서 암 진단비 지급 사유를 찾아 줘",
  tool: "1990년 5월 3일생 보험나이 계산해줘",
  hitl: "계약번호 P-1001 해지해줘",
  long: "암 진단비 지급 사유와 감액 기간, 지급하지 않는 사유를 조항별로 자세히 설명해줘",
  err: "가입 가능한 나이와 보험기간을 알려줘",
  reconnect: "보험료 납입면제 조건 알려줘",
};

export default async function capture(ctx: BrowserContext, env: CaptureEnv): Promise<void> {
  const shots = await run(ctx, { baseUrl: env.BASE_URL, outDir: env.OUT_DIR });
  const captions = Object.fromEntries(shots.filter((s) => s.ok).map((s) => [s.file, s.note ? `${s.title} · ${s.note}` : s.title]));
  fs.writeFileSync(path.join(env.OUT_DIR, "captions.json"), JSON.stringify(captions, null, 2));
}

export async function run(context: BrowserContext, env: Env): Promise<Shot[]> {
  const shots: Shot[] = [];
  fs.mkdirSync(env.outDir, { recursive: true });
  const snap = async (p: Page, file: string, title: string, note?: string) => {
    try { await p.screenshot({ path: path.join(env.outDir, file) }); shots.push({ file, title, ok: true, note }); }
    catch (e) { shots.push({ file, title, ok: false, note: `${note ?? ""} ${(e as Error).message}`.trim() }); }
  };
  const fail = (file: string, title: string, why: string) => shots.push({ file, title, ok: false, note: why });
  const ask = async (p: Page, text: string) => { await p.locator("textarea").fill(text); await p.keyboard.press("Enter"); };
  const idle = (p: Page, timeout = 120_000) => p.waitForFunction(() => !document.querySelector(".send.stop"), null, { timeout });
  const step = async (title: string, fn: () => Promise<void>) => {
    try { await fn(); } catch (e) { fail(`x-${shots.length}.png`, title, (e as Error).message.split("\n")[0]); }
  };

  const main = await context.newPage();
  await main.setViewportSize(VIEW);
  await main.emulateMedia({ colorScheme: "dark" }); // light must still be the default
  await main.goto(env.baseUrl);
  await main.waitForSelector(".welcome h1", { timeout: 60_000 });
  await snap(main, "01-main-empty.png", "빈 화면 (OS 다크에서도 라이트로 시작)");

  // debug window: hidden shortcut
  let dbg: Page | null = null;
  await step("디버그 창 열기 (Ctrl+Shift+D)", async () => {
    const [p] = await Promise.all([context.waitForEvent("page", { timeout: 10_000 }), main.keyboard.press("Control+Shift+D")]);
    dbg = p; await dbg.setViewportSize(VIEW); await dbg.waitForSelector(".dtop");
  });
  const D = () => dbg as unknown as Page;

  // Langfuse follow: the toggle click opens the named window first (popup-blocker safe)
  let lf: Page | null = null;
  if (dbg) await step("Langfuse 따라가기 켜기", async () => {
    const [p] = await Promise.all([context.waitForEvent("page", { timeout: 10_000 }), D().click(".tg")]);
    lf = p; await lf.setViewportSize(VIEW);
  });
  const L = () => lf as unknown as Page;
  const traceOf = async () => (dbg ? (await D().locator(".card dd.mono").first().innerText()).trim() : "");
  const waitLangfuse = async (trace: string) => {
    if (!lf || !/^[0-9a-f]{32}$/.test(trace)) return false;
    try { await L().waitForURL(new RegExp(trace), { timeout: 60_000 }); } catch { return false; }
    // ingestion lag: reload until the trace page stops saying it is missing (max 60 s)
    for (let i = 0; i < 6; i++) {
      await L().waitForLoadState("networkidle").catch(() => {});
      if (!/not found|찾을 수 없/i.test(await L().locator("body").innerText().catch(() => ""))) return true;
      await L().waitForTimeout(10_000); await L().reload();
    }
    return true;
  };

  // 1) document question: progress -> streaming -> answer with sources (+ debug running/done, Langfuse)
  await main.bringToFront();
  await ask(main, Q.doc);
  await step("진행 단계", async () => { await main.waitForSelector(".answer .prog", { timeout: 30_000 }); await main.waitForTimeout(450); await snap(main, "02-main-progress.png", "로딩·진행 단계 (질문 이해 → 문서 찾기)"); });
  if (dbg) await step("디버그 실행 중", async () => { await D().waitForSelector(".turns button", { timeout: 15_000 }); await snap(D(), "03-debug-running.png", "디버그 창 · 실행 중"); });
  await step("스트리밍", async () => { await main.waitForSelector(".answer .caret", { timeout: 90_000, state: "attached" }); await snap(main, "04-main-streaming.png", "답변 스트리밍 (커서·답변 쓰는 중)"); });
  await idle(main);
  await main.waitForTimeout(500);
  await snap(main, "05-main-answer.png", "답변 완료 · 근거 문서 칩");
  await step("근거 펼침", async () => { await main.locator(".answer .src").first().click(); await main.waitForTimeout(300); await snap(main, "06-main-source-open.png", "근거 문서 펼침 (원문 조각)"); });
  const t1 = await traceOf();
  if (dbg) await snap(D(), "07-debug-done.png", "디버그 창 · 완료 (타임라인·토큰·trace_id)");
  if (lf) { const ok = await waitLangfuse(t1); await snap(L(), "08-langfuse-q1.png", `Langfuse 창 · 질문 1 trace ${t1.slice(0, 12)}`, ok ? undefined : "trace 주소로 바뀌지 않음(60초)"); }

  // 2) tool question: Langfuse window must follow to the new trace (same window)
  await main.bringToFront();
  await ask(main, Q.tool);
  await idle(main); await main.waitForTimeout(500);
  await snap(main, "09-main-tool.png", "도구 질문 답변 · 확인한 정보");
  const t2 = await traceOf();
  if (dbg) { await D().locator(".wf .wr:has(.k.tool)").first().click().catch(() => {}); await snap(D(), "10-debug-tool-io.png", "디버그 창 · tool 입력/결과"); }
  if (lf) { const ok = await waitLangfuse(t2); await snap(L(), "11-langfuse-q2.png", `Langfuse 창 · 질문 2 로 이동 (${t2.slice(0, 12)}), 창 수 ${context.pages().length}`, ok ? undefined : "trace 주소로 바뀌지 않음(60초)"); }

  // 3) HITL: pending card, then approve
  await main.bringToFront();
  await ask(main, Q.hitl);
  await step("승인 대기", async () => { await main.waitForSelector(".approval .btn.primary", { timeout: 120_000 }); await main.waitForTimeout(400); await snap(main, "12-main-hitl-pending.png", "승인 대기 카드"); });
  await step("승인 후", async () => { await main.click(".approval .btn.primary"); await idle(main); await main.waitForTimeout(500); await snap(main, "13-main-hitl-approved.png", "승인 후 처리 결과"); });

  // 4) cancel: long question, stop after the first step event
  await ask(main, Q.long);
  await step("취소", async () => {
    await main.waitForSelector(".send.stop", { timeout: 30_000 });
    await main.waitForTimeout(1200); // past the first step event
    await main.click(".send.stop");
    await main.waitForSelector(".stopped", { timeout: 90_000 }); await main.waitForTimeout(300);
    await snap(main, "14-main-cancelled.png", "취소 (받은 내용까지 남김)");
  });

  // 5) reconnect: cut the SSE after a few events, hold the re-attach for 4 s (network interception)
  await step("재연결", async () => {
    let cut = false;
    await main.route("**/agent/run", async (route) => {
      if (cut) return route.continue();
      cut = true;
      const res = await route.fetch({ timeout: 240_000 }).catch(() => null);
      if (!res) return route.abort().catch(() => {});
      const blocks = (await res.text()).split("\n\n").filter(Boolean);
      const keep = blocks.slice(0, Math.min(8, Math.max(2, blocks.length - 3))).join("\n\n") + "\n\n";
      await route.fulfill({ status: 200, headers: { "content-type": "text/event-stream" }, body: keep }).catch(() => {});
    });
    await main.route("**/agent/runs/*/stream", async (route) => { await new Promise((r) => setTimeout(r, 4000)); await route.continue().catch(() => {}); });
    await ask(main, Q.reconnect);
    await main.waitForSelector(".banner.on", { timeout: 120_000 }); await main.waitForTimeout(300);
    await snap(main, "15-main-reconnecting.png", "재연결 중 배너 (네트워크 가로채기로 재현)");
    await idle(main); await main.waitForTimeout(500);
    await snap(main, "16-main-reconnected.png", "재연결 후 이어 받은 답변 (Last-Event-ID)");
    await main.unroute("**/agent/run"); await main.unroute("**/agent/runs/*/stream");
  });

  // 6) error: stream cut and every re-attach refused (network interception); the run still has a trace
  await step("오류", async () => {
    let cut = false;
    await main.route("**/agent/run", async (route) => {
      if (cut) return route.continue();
      cut = true;
      const res = await route.fetch({ timeout: 240_000 }).catch(() => null);
      if (!res) return route.abort().catch(() => {});
      const blocks = (await res.text()).split("\n\n").filter(Boolean);
      await route.fulfill({ status: 200, headers: { "content-type": "text/event-stream" }, body: blocks.slice(0, 3).join("\n\n") + "\n\n" }).catch(() => {});
    });
    await main.route("**/agent/runs/*/stream", (route) => route.abort("connectionreset").catch(() => {}));
    await ask(main, Q.err);
    await main.waitForSelector(".err", { timeout: 120_000 }); await main.waitForTimeout(300);
    await snap(main, "17-main-error.png", "오류 안내 (네트워크 가로채기로 재현)");
    await main.unroute("**/agent/run"); await main.unroute("**/agent/runs/*/stream");
    if (dbg) { await D().waitForSelector(".card.errc", { timeout: 10_000 }); await snap(D(), "18-debug-error.png", "디버그 창 · 오류 상세"); }
    const t3 = await traceOf();
    if (lf) { const ok = await waitLangfuse(t3); await snap(L(), "19-langfuse-error-run.png", `Langfuse 창 · 오류 난 질문의 trace ${t3.slice(0, 12)}`, ok ? undefined : "trace 주소로 바뀌지 않음(60초)"); }
  });

  // 7) dark (explicit choice), debug list
  await main.bringToFront();
  await main.click("button[aria-label='다크 모드로 전환']");
  await main.waitForTimeout(300);
  await snap(main, "20-main-dark.png", "다크 (직접 선택)");
  await main.click("button[aria-label='라이트 모드로 전환']");
  if (dbg) { await D().locator(".turns button").first().click().catch(() => {}); await snap(D(), "21-debug-list.png", "디버그 창 · 질문별 실행 목록"); }

  fs.writeFileSync(path.join(env.outDir, "capture.json"), JSON.stringify({ shots, pages: context.pages().length, traces: { t1, t2 } }, null, 2));
  return shots;
}
