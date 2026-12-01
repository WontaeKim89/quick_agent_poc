// Small markdown subset for answers: paragraphs, lists, **bold**, `code`, and [n] citation chips.
// Built as React nodes (no innerHTML), so model output can never inject markup.
import { Fragment, type ReactNode } from "react";

function inline(text: string, onCite: (n: number) => void, key: string): ReactNode[] {
  const out: ReactNode[] = [];
  const re = /(\*\*[^*]+\*\*|`[^`]+`|\[\d+\](?:\s*,?\s*\[\d+\])*)/g;
  let last = 0;
  let m: RegExpExecArray | null;
  let i = 0;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    const t = m[0];
    if (t.startsWith("**")) out.push(<strong key={`${key}-${i++}`}>{t.slice(2, -2)}</strong>);
    else if (t.startsWith("`")) out.push(<code key={`${key}-${i++}`}>{t.slice(1, -1)}</code>);
    else
      for (const n of t.match(/\d+/g)!.map(Number))
        out.push(
          <button key={`${key}-${i++}`} className="cite" onClick={() => onCite(n)} aria-label={`출처 ${n} 보기`}>
            {n}
          </button>,
        );
    last = m.index + t.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export function Markdown({ text, onCite }: { text: string; onCite: (n: number) => void }) {
  const blocks: ReactNode[] = [];
  let list: { ordered: boolean; items: string[] } | null = null;
  const flush = () => {
    if (!list) return;
    const Tag = list.ordered ? "ol" : "ul";
    blocks.push(<Tag key={`l${blocks.length}`}>{list.items.map((it, j) => <li key={j}>{inline(it, onCite, `li${blocks.length}-${j}`)}</li>)}</Tag>);
    list = null;
  };
  text.split("\n").forEach((raw, idx) => {
    const line = raw.trimEnd();
    const bullet = line.match(/^\s*[*-]\s+(.*)$/);
    const num = line.match(/^\s*\d+[.)]\s+(.*)$/);
    if (bullet || num) {
      const ordered = !!num;
      if (!list || list.ordered !== ordered) { flush(); list = { ordered, items: [] }; }
      list.items.push((bullet ?? num)![1]);
      return;
    }
    flush();
    if (!line.trim()) return;
    const h = line.match(/^#{1,4}\s+(.*)$/);
    blocks.push(h ? <h4 key={idx}>{inline(h[1], onCite, `h${idx}`)}</h4> : <p key={idx}>{inline(line, onCite, `p${idx}`)}</p>);
  });
  flush();
  return <Fragment>{blocks}</Fragment>;
}
