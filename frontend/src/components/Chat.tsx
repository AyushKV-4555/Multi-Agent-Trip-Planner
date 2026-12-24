import { useEffect, useRef, useState } from "react";
import Markdown from "react-markdown";
import type { Message } from "../api";

/** The conversation: ask questions, change details, or type a choice ("2", "haan") at any step. */
export function Chat({ messages, pending, busy, progress, onSend }: {
  messages: Message[]; pending: string | null; busy: boolean; progress: string[]; onSend: (text: string) => void;
}) {
  const [text, setText] = useState("");
  const end = useRef<HTMLDivElement>(null);
  useEffect(() => { end.current?.scrollIntoView({ behavior: "smooth" }); }, [messages.length, pending, progress.length]);

  return (
    <div className="flex min-h-0 flex-1 flex-col rounded-xl border border-slate-200 bg-white shadow-sm">
      <div className="border-b border-slate-200 px-4 py-2 text-sm font-semibold text-slate-800">Chat with your planner</div>
      <div className="min-h-0 flex-1 space-y-2 overflow-y-auto p-3 text-sm">
        {messages.map((m, i) => <Bubble key={i} m={m} />)}
        {pending && !busy && <Bubble m={{ role: "assistant", content: pending }} />}
        {busy && (
          <div className="space-y-0.5 text-xs text-slate-500">
            {progress.map((p, i) => (
              <div key={i} className={i === progress.length - 1 ? "text-teal-800" : ""}>
                {i === progress.length - 1 ? <span className="pulse-dot mr-1">●</span> : "✓ "}{p}
              </div>
            ))}
            {!progress.length && <div><span className="pulse-dot mr-1">●</span>Working…</div>}
          </div>
        )}
        <div ref={end} />
      </div>
      <form className="flex gap-2 border-t border-slate-200 p-2"
        onSubmit={(e) => { e.preventDefault(); if (text.trim() && !busy) { onSend(text.trim()); setText(""); } }}>
        <input value={text} onChange={(e) => setText(e.target.value)} maxLength={2000} disabled={busy}
          placeholder="Ask about the place, or change something…"
          className="min-w-0 flex-1 rounded-lg border border-slate-300 px-3 py-2 text-sm outline-none focus:border-teal-600" />
        <button disabled={!text.trim() || busy} className="rounded-lg bg-slate-900 px-4 text-sm font-medium text-white disabled:opacity-40">
          Send
        </button>
      </form>
    </div>
  );
}

function Bubble({ m }: { m: Message }) {
  const mine = m.role === "user";
  return (
    <div className={`flex ${mine ? "justify-end" : "justify-start"}`}>
      <div className={`prose-chat max-w-[88%] rounded-2xl px-3 py-2 ${mine ? "bg-teal-700 text-white" : "bg-slate-100 text-slate-800"}`}>
        <Markdown allowedElements={["p", "b", "strong", "em", "ul", "ol", "li", "a", "br", "code"]}>
          {m.content}
        </Markdown>
      </div>
    </div>
  );
}
