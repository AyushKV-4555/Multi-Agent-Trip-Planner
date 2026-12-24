import { useCallback, useEffect, useState } from "react";
import { ApiError, getConversation, sendChat, type ChatInput, type TripState } from "./api";
import { Bookings } from "./components/Bookings";
import { Chat } from "./components/Chat";
import { SearchForm } from "./components/SearchForm";
import { StepPanel } from "./components/Steps";
import { Stepper, TripSummary } from "./components/TripSummary";
import { inr } from "./format";

type View = "plan" | "bookings";

/** The conversation id lives in localStorage (and the URL), so a refresh, or a backend restart,
 *  picks the trip up where it was: the state itself is in the Postgres checkpointer. */
function savedThread(): string | null {
  return new URLSearchParams(location.search).get("thread") ?? localStorage.getItem("tp.thread");
}

export default function App() {
  const [view, setView] = useState<View>("plan");
  const [thread, setThread] = useState<string | null>(savedThread);
  const [state, setState] = useState<TripState | null>(null);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState<string[]>([]);
  const [optimistic, setOptimistic] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(!!thread);

  useEffect(() => {
    const url = new URL(location.href);
    if (thread) {
      localStorage.setItem("tp.thread", thread);
      url.searchParams.set("thread", thread);
    } else {
      localStorage.removeItem("tp.thread");
      url.searchParams.delete("thread");
    }
    history.replaceState(null, "", url);
  }, [thread]);

  const open = useCallback((id: string) => {
    setLoading(true);
    getConversation(id)
      .then((s) => { setState(s); setThread(id); setView("plan"); })
      .catch((e) => { if (e instanceof ApiError && e.status === 404) setThread(null); else setError(e.message); })
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => { if (thread) open(thread); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const send = async (input: ChatInput) => {
    setBusy(true);
    setError(null);
    setProgress([]);
    if ("text" in input) setOptimistic(input.text);
    try {
      const next = await sendChat(input, thread, setThread, (label) => setProgress((p) => [...p, label]));
      setState(next);
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
      setOptimistic(null);
    }
  };

  const newTrip = () => { setThread(null); setState(null); setError(null); setView("plan"); };
  const messages = [...(state?.messages ?? []), ...(optimistic ? [{ role: "user" as const, content: optimistic }] : [])];

  return (
    <div className="flex h-screen flex-col bg-slate-100 text-slate-800">
      <header className="flex items-center gap-4 bg-slate-900 px-4 py-3 text-white">
        <button onClick={newTrip} className="text-lg font-semibold tracking-tight">🧳 Trip Planner</button>
        <nav className="ml-auto flex items-center gap-1 text-sm">
          <NavButton active={view === "plan"} onClick={() => setView("plan")}>Plan a trip</NavButton>
          <NavButton active={view === "bookings"} onClick={() => setView("bookings")}>My bookings</NavButton>
          {state && view === "plan" && (
            <button onClick={newTrip} className="ml-2 rounded-lg border border-white/30 px-3 py-1.5 hover:bg-white/10">New trip</button>
          )}
        </nav>
      </header>

      {error && (
        <div className="flex items-center gap-3 bg-rose-50 px-4 py-2 text-sm text-rose-800">
          {error}<button className="ml-auto underline" onClick={() => setError(null)}>Dismiss</button>
        </div>
      )}

      {view === "bookings" ? (
        <Bookings onOpen={open} />
      ) : loading ? (
        <div className="p-8 text-center text-sm text-slate-500">Restoring your trip…</div>
      ) : !state ? (
        busy ? <Working progress={progress} /> : <SearchForm onSubmit={send} busy={busy} />
      ) : (
        <div className="flex min-h-0 flex-1 flex-col">
          <div className="flex flex-wrap items-center gap-4 border-b border-slate-200 bg-white px-4 py-3">
            <Stepper stage={busy && state.stage === "hotel" ? "itinerary" : state.stage} />
            {state.budget && <span className="ml-auto text-sm text-slate-500">Total <b className="tabular-nums text-slate-900">{inr(state.budget.total)}</b></span>}
          </div>
          <div className="grid min-h-0 flex-1 gap-4 p-4 lg:grid-cols-[1fr_380px]">
            <main className="min-h-0 overflow-y-auto pr-1">
              {busy && <div className="mb-3 rounded-lg bg-slate-900 px-4 py-2 text-sm text-white">
                <span className="pulse-dot mr-2">●</span>{progress.at(-1) ?? "Working"}…</div>}
              <StepPanel state={state} busy={busy} send={send} />
              {!state.pending && state.booking && (
                <div className="mt-4 flex gap-2">
                  <button onClick={() => setView("bookings")} className="rounded-lg border border-teal-700 px-4 py-2 text-sm font-medium text-teal-800 hover:bg-teal-50">My bookings</button>
                  <button onClick={newTrip} className="rounded-lg bg-orange-500 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-600">Plan another trip</button>
                </div>
              )}
            </main>
            <aside className="flex min-h-0 flex-col gap-4">
              <TripSummary state={state} />
              <Chat messages={messages} pending={state.pending?.message ?? null} busy={busy} progress={progress}
                onSend={(text) => send({ text })} />
            </aside>
          </div>
        </div>
      )}
    </div>
  );
}

function NavButton({ active, onClick, children }: { active: boolean; onClick: () => void; children: React.ReactNode }) {
  return (
    <button onClick={onClick} className={`rounded-lg px-3 py-1.5 ${active ? "bg-white/15 font-medium" : "text-slate-300 hover:text-white"}`}>
      {children}
    </button>
  );
}

function Working({ progress }: { progress: string[] }) {
  return (
    <div className="mx-auto mt-16 w-full max-w-md rounded-xl bg-white p-6 shadow">
      <p className="font-semibold text-slate-900">Planning your trip…</p>
      <ul className="mt-3 space-y-1 text-sm text-slate-600">
        {progress.map((p, i) => <li key={i}>{i === progress.length - 1 ? <span className="pulse-dot mr-1 text-teal-700">●</span> : "✓ "}{p}</li>)}
      </ul>
    </div>
  );
}
