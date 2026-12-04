// Screenshots of the deployed staging UI behind Entra (Easy Auth), no human sign-in.
// Run by deploy-staging.yml action=capture; also works against a local server (no auth).
//
//   node --import tsx infra/capture.mjs
//
// env in:  BASE_URL (web), OUT_DIR, optional LANGFUSE_URL, LANGFUSE_PROJECT (wlagent-staging),
//          AUTH_TOKEN (Entra bearer for web + lf), LF_EMAIL / LF_PASSWORD (Langfuse init user)
//
// Before the screen script runs, this file: opens one authenticated context (1440x900, light,
// ko-KR), signs in to Langfuse with the init user (session cookie stays in the context), asks one
// document question in the UI and waits until its trace shows up in Langfuse (max 60 s).
//
// Screen script contract (ui/e2e/capture.ts, written by the UI side):
//   import type { BrowserContext } from "playwright";
//   export default async function capture(ctx: BrowserContext, env: {
//     BASE_URL: string; LANGFUSE_URL: string; LANGFUSE_PROJECT: string; OUT_DIR: string; TRACE_ID: string;
//   }): Promise<void>
//   - use ctx.newPage() only (a new context has no auth); write OUT_DIR/NN-<name>.png,
//     optional OUT_DIR/captions.json {"01-x.png": "what to look at"}
//   - type-only playwright imports; value imports must be in ui/package.json (CI runs npm ci in ui/)
// Without that file: 01-home, 02-doc-answer, 03-langfuse-trace.
// Never log the token, the password or page text (public repo logs).
import { existsSync, mkdirSync } from "node:fs";
import { resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { chromium } from "playwright";

const env = {
  BASE_URL: (process.env.BASE_URL || "http://localhost:8000").replace(/\/$/, ""),
  LANGFUSE_URL: (process.env.LANGFUSE_URL || "").replace(/\/$/, ""),
  LANGFUSE_PROJECT: process.env.LANGFUSE_PROJECT || "wlagent-staging",
  OUT_DIR: resolve(process.env.OUT_DIR || "capture-out"),
  TRACE_ID: "",
};
mkdirSync(env.OUT_DIR, { recursive: true });
const SCRIPT = resolve("ui/e2e/capture.ts");
const custom = existsSync(SCRIPT);
const shot = (page, name) => page.screenshot({ path: `${env.OUT_DIR}/${name}.png`, fullPage: true });

const browser = await chromium.launch();
const ctx = await browser.newContext({
  viewport: { width: 1440, height: 900 },
  colorScheme: "light",
  locale: "ko-KR",
  // ponytail: header goes to every origin the page loads; the token is audience-scoped and 1 h
  extraHTTPHeaders: process.env.AUTH_TOKEN ? { Authorization: `Bearer ${process.env.AUTH_TOKEN}` } : {},
});

ctx.setDefaultNavigationTimeout(120_000); // web / lf scale from zero (min replicas 0)
ctx.setDefaultTimeout(60_000);

try {
  const page = await ctx.newPage();

  // Langfuse's own sign-in (behind the same Easy Auth). Cookie is reused by every page in ctx.
  if (env.LANGFUSE_URL && process.env.LF_EMAIL && process.env.LF_PASSWORD) {
    await page.goto(`${env.LANGFUSE_URL}/auth/sign-in`);
    await page.locator('input[name="email"]').fill(process.env.LF_EMAIL);
    await page.locator('input[name="password"]').fill(process.env.LF_PASSWORD);
    await page.locator('button[type="submit"]').first().click();
    await page.waitForURL((u) => !u.pathname.startsWith("/auth/"), { timeout: 30_000 });
    console.log("langfuse: signed in");
  }

  // Home, then one document question typed into the composer.
  await page.goto(env.BASE_URL, { waitUntil: "domcontentloaded" });
  await page.locator("#q").waitFor({ timeout: 120_000 });
  await page.waitForLoadState("networkidle");
  if (!custom) await shot(page, "01-home");
  const q = process.env.CAPTURE_QUESTION || "약관에서 암 진단비 지급 사유를 찾아 줘";
  const run = page.waitForResponse((r) => r.url().endsWith("/agent/run") && r.request().method() === "POST", { timeout: 60_000 });
  await page.locator("#q").fill(q);
  await page.locator('button[aria-label="보내기"]').click();
  const body = await (await run).text(); // resolves when the SSE stream ends
  const started = body.split("\n").find((l) => l.startsWith("data:") && l.includes('"RUN_STARTED"'));
  env.TRACE_ID = started ? JSON.parse(started.slice(5)).metadata?.trace_id || "" : "";
  if (!/"RUN_FINISHED"/.test(body)) console.log("warn: stream had no RUN_FINISHED");
  await page.locator(".caret").waitFor({ state: "detached", timeout: 30_000 }).catch(() => {});
  await page.waitForTimeout(800); // last render / scroll
  if (!custom) await shot(page, "02-doc-answer");
  console.log(`trace_id: ${env.TRACE_ID || "(none)"}`);

  // Trace reaches Langfuse a few seconds after the run (OTel batch export): retry up to 60 s.
  if (env.LANGFUSE_URL && env.TRACE_ID) {
    const url = `${env.LANGFUSE_URL}/project/${env.LANGFUSE_PROJECT}/traces/${env.TRACE_ID}`;
    let found = false;
    for (const t0 = Date.now(); !found && Date.now() - t0 < 60_000; ) {
      await page.goto(url);
      await page.waitForLoadState("networkidle").catch(() => {});
      await page.waitForTimeout(1500);
      found = (await page.getByText(/not found|no trace|404/i).count()) === 0;
      if (!found) await page.waitForTimeout(5000);
    }
    console.log(`langfuse trace: ${found ? "found" : "not found after 60 s"}`);
    if (!custom) await shot(page, "03-langfuse-trace");
  }
  await page.close();

  if (custom) {
    Object.assign(process.env, env);
    const mod = await import(pathToFileURL(SCRIPT).href);
    await mod.default(ctx, { ...env });
  }
} finally {
  await browser.close();
}
