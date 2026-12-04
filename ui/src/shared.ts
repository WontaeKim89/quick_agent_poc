// Shared by the chat window and the debug window.

export type Info = {
  name: string; description: string; pattern: string; env: string;
  features?: { knowledge?: boolean; approval?: boolean; pii?: boolean };
  ui: {
    brand?: string; greeting?: string; suggestions?: string[];
    theme?: { accent?: string; accent_ink?: string; radius?: number };
    tool_labels?: Record<string, string>; field_labels?: Record<string, string>;
    debug_window?: boolean; langfuse_url?: string; langfuse_project?: string;
  };
};

const store = {
  get: (k: string) => { try { return localStorage.getItem(k); } catch { return null; } },
  set: (k: string, v: string) => { try { localStorage.setItem(k, v); } catch { /* private mode */ } },
};
export { store };

// Light is the default regardless of the OS setting; only an explicit choice is remembered.
export const initialTheme = (): "light" | "dark" => (store.get("wl-theme") === "dark" ? "dark" : "light");

// White-label: the domain's theme tokens override the defaults at runtime.
export function applyBrand(info: Info | null) {
  const t = info?.ui.theme;
  const root = document.documentElement;
  if (t?.accent) root.style.setProperty("--brand", t.accent);
  if (t?.accent_ink) root.style.setProperty("--brand-ink", t.accent_ink);
  if (t?.radius) root.style.setProperty("--radius", `${t.radius}px`);
}
