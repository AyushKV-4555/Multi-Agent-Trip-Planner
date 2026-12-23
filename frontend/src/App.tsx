import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, disrupt, getHealth, getThread, sendMessage, travellerCount, type Progress, type Turn,
         type Usage } from "./api";
import { StepPlayer, type Step } from "./pacer";
import { Bookings } from "./components/Bookings";
import { Budget } from "./components/Budget";
import { Chat, type Message } from "./components/Chat";
import { ChoicePanel, hasCards } from "./components/ChoicePanel";
import { SearchForm } from "./components/SearchForm";
import { Stepper, TripSummary } from "./components/TripSummary";
import { Itinerary } from "./components/Itinerary";
import { inr } from "./format";

// Leaflet is the heaviest dependency: load it only when the map tab is opened.
const TripMap = lazy(() => import("./components/TripMap").then((m) => ({ default: m.TripMap })));

type Tab = "itinerary" | "map" | "budget" | "bookings";

const STATUS_STYLE: Record<string, string> = {
  draft: "bg-white/15 text-white",
  approved: "bg-sky-400/20 text-sky-100",
  booked: "bg-emerald-400/20 text-emerald-100",
  cancelled: "bg-red-400/25 text-red-100",
};

function userId(): string {
  let id = localStorage.getItem("tp.user");
  if (!id) {
    id = `u-${crypto.randomUUID().slice(0, 8)}`;
    localStorage.setItem("tp.user", id);
  }
  return id;
}

/** With clickable options under the chat, the numbered list in the reply is redundant: keep the
 *  question line, drop the list (the CLI still gets the full text from the same reply). */
function forChat(t: Turn): string {
  const text = t.brief ?? t.reply;
  if (!t.pending?.options.length) return text;
  const at = text.lastIndexOf(t.pending.text);
  return at >= 0 ? `${text.slice(0, at)}**${t.pending.text}**` : text;
}

const savedMessages = (thread: string | null): Message[] => {
  if (!thread) return [];
  try {
    return JSON.parse(localStorage.getItem(`tp.msgs.${thread}`) ?? "[]");
  } catch {
    return [];
  }
};

export default function App() {
  const [thread, setThread] = useState<string | null>(
    () => new URLSearchParams(location.search).get("thread") ?? localStorage.getItem("tp.thread"));
  const [messages, setMessages] = useState<Message[]>(() => savedMessages(thread));
  const [turn, setTurn] = useState<Turn | null>(null);
  const [busy, setBusy] = useState(false);
  const [live, setLive] = useState<Step[]>([]);
  const [tab, setTab] = useState<Tab>("itinerary");
  const [demo, setDemo] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);

  useEffect(() => { getHealth().then((h) => setDemo(h.demo_mode)).catch(() => {}); }, []);

  // Keep the conversation id in the URL (shareable, survives reloads) and in localStorage.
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

  useEffect(() => {
    if (thread) localStorage.setItem(`tp.msgs.${thread}`, JSON.stringify(messages.slice(-60)));
  }, [thread, messages]);

  // Resume once, on page load: the server is the source of truth for the plan; messages are a
  // local convenience. (Not on every thread change: a new conversation gets its id while its
  // first turn is still running, before there is any state to fetch.)
  const initialThread = useRef(thread);
  useEffect(() => {
    const id = initialThread.current;
    if (!id) return;
    getThread(id)
      .then((t) => {
        setTurn((current) => current ?? t);
        setMessages((m) => (m.length ? m : [{ role: "system", text: "Conversation resumed" },
                                             { role: "assistant", text: forChat(t) }]));
      })
      .catch((e) => {
        if (e instanceof ApiError && e.status === 404) {
          setThread((cur) => (cur === id ? null : cur));
          setMessages([]);
        }
      });
  }, []);

  const send = useCallback(async (text: string, choice?: number) => {
    setMessages((m) => [...m, { role: "user", text }]);
    setBusy(true);
    setLive([]);
    const steps: Progress[] = [];
    const player = new StepPlayer(setLive);
    try {
      const t = await sendMessage(text, thread, userId(), {
        onThread: setThread,
        onProgress: (p) => {
          if ((p.state ?? "done") === "done") steps.push(p);
          player.push(p);
        },
      }, choice);
      await player.drained();  // let the steps play out before the answer appears
      setTurn(t);
      const usage = t.usage?.calls !== undefined ? (t.usage as Usage) : undefined;
      setMessages((m) => [
        ...m,
        // Guardrail notes (e.g. "I removed a card number") come before the reply they shaped.
        ...(t.notices ?? []).map((n) => ({ role: "system" as const, text: `🔒 ${n}` })),
        { role: "assistant", text: forChat(t), steps, usage },
      ]);
      if (t.changes.length) setTab("itinerary");
      if (t.status === "booked" && turn?.status !== "booked") setTab("bookings");
    } catch (e) {
      player.stop();
      setMessages((m) => [...m, { role: "system", text: `⚠️ ${e instanceof Error ? e.message : "Request failed"}` }]);
    } finally {
      setBusy(false);
      setRefreshKey((k) => k + 1);
    }
  }, [thread, turn]);

  const onDisrupt = useCallback(async (kind: string, component: string, delay = 0) => {
    if (!thread) return;
    setBusy(true);
    setMessages((m) => [...m, { role: "system", text: `Simulated supplier event: ${kind.replace(/_/g, " ")} (${component})` }]);
    setLive([{ node: "disrupt", label: "Assessing the disruption", events: [], done: false }]);
    try {
      const [t] = await Promise.all([disrupt(thread, kind, component, delay),
                                     new Promise((r) => setTimeout(r, 1200))]);
      setTurn(t);
      setMessages((m) => [...m, { role: "assistant", text: forChat(t) }]);
    } catch (e) {
      setMessages((m) => [...m, { role: "system", text: `⚠️ ${e instanceof Error ? e.message : "Request failed"}` }]);
    } finally {
      setBusy(false);
      setRefreshKey((k) => k + 1);
    }
  }, [thread]);

  const newTrip = () => {
    setThread(null);
    setTurn(null);
    setMessages([]);
    setTab("itinerary");
  };

  const plan = turn?.plan ?? null;
  const travellers = travellerCount(turn?.request ?? plan?.request);
  const started = messages.length > 0 || !!turn;
  const cards = !!turn?.pending && hasCards(turn.pending);
  const oneWay = !!turn?.request && (turn.request.one_way || (!!turn.request.start_date && !turn.request.end_date));

  return (
    <div className="flex h-screen flex-col bg-slate-50 text-slate-800">
      <header className="flex items-center justify-between gap-4 bg-slate-900 px-5 py-3 text-white">
        <button onClick={newTrip} disabled={busy} className="flex items-center gap-2.5 text-left">
          <span className="flex h-8 w-8 items-center justify-center rounded-lg bg-teal-500 text-lg">🧭</span>
          <span>
            <span className="block text-base font-semibold leading-tight tracking-tight">Trip Planner</span>
            <span className="block text-[11px] text-slate-400">Trip planning &amp; booking · India</span>
          </span>
        </button>
        {started && turn?.route && (
          <div className="hidden items-center gap-3 text-sm md:flex">
            <span className="font-medium">{turn.route}</span>
            {travellers > 0 && <span className="text-slate-400">{travellers} {travellers === 1 ? "traveller" : "travellers"}</span>}
            {plan && plan.costs.total > 0 && <span className="font-semibold tabular-nums">{inr(plan.costs.total)}</span>}
            {plan && <span className={`rounded px-2 py-0.5 text-xs font-medium capitalize ${STATUS_STYLE[turn.status]}`}>{turn.status}</span>}
          </div>
        )}
        <div className="flex items-center gap-2">
          {demo && <span className="hidden rounded bg-amber-400/20 px-2 py-0.5 text-[11px] text-amber-200 sm:inline">Demo suppliers</span>}
          {started && (
            <button onClick={newTrip} disabled={busy}
              className="rounded-lg border border-white/25 px-3 py-1.5 text-sm hover:bg-white/10 disabled:opacity-40">
              New search
            </button>
          )}
        </div>
      </header>

      {!started ? (
        <SearchForm onSearch={(t) => send(t)} busy={busy} />
      ) : (
        <>
          <Stepper turn={turn} oneWay={oneWay} />
          <main className="flex min-h-0 flex-1 flex-col lg:flex-row">
            <section className="min-h-0 flex-1 overflow-y-auto p-5">
              {cards ? (
                <ChoicePanel pending={turn!.pending!} busy={busy} live={live} travellers={travellers}
                  onChoose={(label, n) => send(label, n)} />
              ) : plan ? (
                <PlanView turn={turn!} tab={tab} setTab={setTab} demo={demo} busy={busy}
                  refreshKey={refreshKey} onDisrupt={onDisrupt} onApprove={() => send("approve")} />
              ) : (
                <Waiting busy={busy} live={live} question={turn?.pending?.text ?? null} />
              )}
            </section>

            <aside className="flex min-h-0 flex-col border-slate-200 bg-slate-50 lg:w-[420px] lg:border-l">
              {turn && (turn.route || plan) && <TripSummary turn={turn} />}
              <div className="min-h-0 flex-1">
                <Chat messages={messages} busy={busy} live={live} pending={turn?.pending ?? null}
                  awaitingApproval={!!turn?.awaiting_approval} onSend={send} />
              </div>
            </aside>
          </main>
        </>
      )}
    </div>
  );
}

function Waiting({ busy, live, question }: { busy: boolean; live: { label: string; done: boolean }[]; question: string | null }) {
  const running = live.find((s) => !s.done);
  return (
    <div className="mx-auto mt-16 max-w-md text-center">
      {busy ? (
        <>
          <div className="mx-auto h-10 w-10 animate-spin rounded-full border-4 border-teal-600 border-t-transparent" />
          <p className="mt-4 text-sm font-medium text-slate-700">{running ? `${running.label}…` : "Reading your request…"}</p>
        </>
      ) : (
        <div className="rounded-xl bg-white p-6 shadow-sm ring-1 ring-slate-200">
          <div className="text-3xl">💬</div>
          <p className="mt-2 text-sm font-medium text-slate-800">{question ?? "Tell me about your trip in the chat."}</p>
          <p className="mt-1 text-xs text-slate-500">Reply in the chat. Your options will show up here as soon as I have what I need.</p>
        </div>
      )}
    </div>
  );
}

interface PlanViewProps {
  turn: Turn;
  tab: Tab;
  setTab: (t: Tab) => void;
  demo: boolean;
  busy: boolean;
  refreshKey: number;
  onDisrupt: (kind: string, component: string, delay?: number) => void;
  onApprove: () => void;
}

function PlanView({ turn, tab, setTab, demo, busy, refreshKey, onDisrupt, onApprove }: PlanViewProps) {
  const plan = turn.plan!;
  return (
    <div className="mx-auto max-w-5xl">
      {turn.awaiting_approval && (
        <div className="mb-4 flex flex-wrap items-center gap-4 rounded-xl bg-white p-4 shadow-sm ring-1 ring-teal-600">
          <div className="flex-1">
            <div className="text-sm font-semibold text-slate-900">Review your trip</div>
            <div className="text-xs text-slate-500">
              Nothing is booked yet. Approve to book everything together, or tell the assistant what to change.
            </div>
          </div>
          <div className="text-right">
            <div className="text-[11px] uppercase tracking-wide text-slate-500">Trip total</div>
            <div className="text-xl font-bold tabular-nums">{inr(plan.costs.total)}</div>
          </div>
          <button onClick={onApprove} disabled={busy}
            className="rounded-lg bg-orange-500 px-6 py-2.5 text-sm font-semibold text-white shadow-sm hover:bg-orange-600 disabled:opacity-50">
            Approve &amp; book
          </button>
        </div>
      )}
      <div className="overflow-hidden rounded-xl bg-white shadow-sm ring-1 ring-slate-200">
        <nav className="flex gap-1 border-b border-slate-200 px-4">
          {(["itinerary", "map", "budget", "bookings"] as Tab[]).map((t) => (
            <button key={t} onClick={() => setTab(t)}
              className={`border-b-2 px-3 py-2.5 text-sm capitalize ${tab === t ? "border-teal-700 font-medium text-teal-800" : "border-transparent text-slate-500 hover:text-slate-800"}`}>
              {t}
              {t === "bookings" && turn.bookings.length > 0 && (
                <span className="ml-1 rounded-full bg-teal-700 px-1.5 text-xs text-white">{turn.bookings.length}</span>
              )}
            </button>
          ))}
        </nav>
        <div className="p-5">
          {tab === "itinerary" && <Itinerary plan={plan} changes={turn.changes} />}
          {tab === "map" && turn.map && (
            <Suspense fallback={<p className="text-sm text-slate-500">Loading map…</p>}>
              <TripMap key={`${turn.thread_id}-${plan.version}`} data={turn.map} />
            </Suspense>
          )}
          {tab === "budget" && <Budget plan={plan} bookings={turn.bookings} />}
          {tab === "bookings" && (
            <Bookings turn={turn} demo={demo} busy={busy} refreshKey={refreshKey} onDisrupt={onDisrupt} />
          )}
        </div>
      </div>
    </div>
  );
}
