import { useEffect, useRef, useState } from "react";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Pending, Progress, Usage } from "../api";
import { stepDetail, type Step } from "../pacer";
import { hasCards } from "./ChoicePanel";

export interface Message {
  role: "user" | "assistant" | "system";
  text: string;
  steps?: Progress[];
  usage?: Usage;
}

function usageLine(u: Usage): string {
  if (!u.calls) return "no language-model calls";
  const secs = (u.llm_ms / 1000).toFixed(1);
  return `${u.calls} model call${u.calls > 1 ? "s" : ""} · ${u.tokens.toLocaleString("en-IN")} tokens · ${secs}s`
    + (u.failed ? ` · ${u.failed} retried` : "");
}

const EXAMPLES = [
  "4 days in Goa from Lucknow from 15 Jan, 2 adults, budget 90k",
  "Jaipur from Delhi 5–8 Feb, family of 4 with 2 kids, vegetarian, relaxed pace",
  "Manali from Chandigarh next weekend, 3 friends, no flights, 15k per person",
];

interface Props {
  messages: Message[];
  busy: boolean;
  live: Step[];
  pending: Pending | null;
  awaitingApproval: boolean;
  onSend: (text: string, choice?: number) => void;
}

export function Chat({ messages, busy, live, pending, awaitingApproval, onSend }: Props) {
  const [text, setText] = useState("");
  const end = useRef<HTMLDivElement>(null);

  // Block body on purpose: newer browsers return a Promise from scrollIntoView, and an effect
  // must return nothing or a cleanup function.
  useEffect(() => {
    end.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, live]);

  const send = (t: string) => {
    const v = t.trim();
    if (!v || busy) return;
    onSend(v);
    setText("");
  };

  return (
    <div className="flex h-full flex-col">
      <div className="flex-1 space-y-4 overflow-y-auto px-4 py-5">
        {messages.length === 0 && (
          <div className="mx-auto max-w-md pt-10 text-center">
            <div className="text-4xl">🧭</div>
            <h2 className="mt-3 text-lg font-semibold">Where to?</h2>
            <p className="mt-1 text-sm text-stone-500">
              Tell me the trip in your own words. I'll find transport and a hotel, plan each day,
              check the weather and budget, and book it when you approve.
            </p>
            <div className="mt-5 space-y-2">
              {EXAMPLES.map((e) => (
                <button key={e} onClick={() => send(e)}
                  className="block w-full rounded-lg border border-stone-200 bg-white px-3 py-2 text-left text-sm hover:border-teal-600 hover:bg-teal-50">
                  {e}
                </button>
              ))}
            </div>
          </div>
        )}

        {messages.map((m, i) => <Bubble key={i} m={m} />)}

        {busy && (
          <div className="max-w-[90%] rounded-2xl rounded-tl-sm border border-stone-200 bg-white px-4 py-3 text-sm">
            <ol className="space-y-1">
              {live.map((s, i) => s.done ? (
                <li key={i} className="flex gap-2 text-stone-600">
                  <span className="w-3.5 shrink-0 text-center text-teal-600">✓</span>
                  <span>{s.label}{stepDetail(s.node, s.events) && <span className="text-stone-400"> · {stepDetail(s.node, s.events)}</span>}</span>
                </li>
              ) : (
                <li key={i} className="flex items-center gap-2 text-stone-800">
                  <span className="inline-block h-3.5 w-3.5 shrink-0 animate-spin rounded-full border-2 border-teal-600 border-t-transparent" />
                  <span>{s.label}…</span>
                </li>
              ))}
              {!live.some((s) => !s.done) && (
                <li className="flex items-center gap-2 text-stone-500">
                  <span className="pulse-dot inline-block h-2 w-2 rounded-full bg-teal-600" />
                  {live.length ? "Working…" : "Reading your message…"}
                </li>
              )}
            </ol>
          </div>
        )}
        <div ref={end} />
      </div>

      {!busy && pending?.options.length && !hasCards(pending) ? (
        <div className="flex flex-wrap gap-2 border-t border-stone-200 bg-stone-50 px-4 py-2">
          {pending.options.map((o, i) => (
            <button key={i} onClick={() => onSend(o.label, i + 1)} title={o.description}
              className="rounded-lg border border-teal-700 bg-white px-3 py-1 text-left text-sm text-teal-800 hover:bg-teal-700 hover:text-white">
              {i + 1}. {o.label}
            </button>
          ))}
        </div>
      ) : null}
      {!busy && awaitingApproval && !pending && (
        <div className="flex flex-wrap gap-2 border-t border-stone-200 bg-stone-50 px-4 py-2">
          <button onClick={() => send("approve")}
            className="whitespace-nowrap rounded-full bg-teal-700 px-4 py-1 text-sm font-medium text-white hover:bg-teal-800">
            Approve &amp; book
          </button>
          {["a cheaper hotel", "a more relaxed pace", "faster travel"].map((s) => (
            <button key={s} onClick={() => send(s)}
              className="whitespace-nowrap rounded-full border border-stone-300 bg-white px-3 py-1 text-sm hover:border-stone-500">
              {s}
            </button>
          ))}
        </div>
      )}

      <form className="flex gap-2 border-t border-stone-200 bg-white p-3"
        onSubmit={(e) => { e.preventDefault(); send(text); }}>
        <input value={text} onChange={(e) => setText(e.target.value)} disabled={busy} maxLength={2000}
          placeholder={busy ? "Working on it…" : "Ask anything or tell me what to change"}
          className="flex-1 rounded-lg border border-stone-300 px-3 py-2 text-sm outline-none focus:border-teal-600 disabled:bg-stone-100" />
        <button disabled={busy || !text.trim()}
          className="rounded-lg bg-stone-800 px-4 text-sm font-medium text-white disabled:opacity-40">
          Send
        </button>
      </form>
    </div>
  );
}

function Bubble({ m }: { m: Message }) {
  if (m.role === "system")
    return <div className="text-center text-xs text-stone-400">{m.text}</div>;
  if (m.role === "user")
    return (
      <div className="ml-auto max-w-[85%] rounded-2xl rounded-tr-sm bg-stone-800 px-4 py-2 text-sm text-white">
        {m.text}
      </div>
    );
  return (
    <div className="prose-chat max-w-[92%] rounded-2xl rounded-tl-sm border border-stone-200 bg-white px-4 py-3 text-sm">
      <ReactMarkdown remarkPlugins={[remarkGfm]}
        components={{ a: (props) => <a {...props} target="_blank" rel="noreferrer" /> }}>
        {m.text}
      </ReactMarkdown>
      {m.steps && m.steps.length > 0 && (
        <details className="mt-2 text-xs text-stone-400">
          <summary className="cursor-pointer">What I did ({m.steps.length} steps)</summary>
          <ol className="mt-1 space-y-0.5">
            {m.steps.map((s, i) => <li key={i}>{s.label}{s.events.length ? ` · ${s.events.join(" · ")}` : ""}</li>)}
          </ol>
          {m.usage && <p className="mt-1">{usageLine(m.usage)}</p>}
        </details>
      )}
    </div>
  );
}
