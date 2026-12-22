import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import { ApiError, disrupt, getHealth, getThread, sendMessage, type Progress, type Turn, type Usage } from "./api";
import { StepPlayer, type Step } from "./pacer";
import { Bookings } from "./components/Bookings";
import { Budget } from "./components/Budget";
import { Chat, type Message } from "./components/Chat";
import { Itinerary } from "./components/Itinerary";
import { day, inr } from "./format";

// Leaflet is the heaviest dependency: load it only when the map tab is opened.
const TripMap = lazy(() => import("./components/TripMap").then((m) => ({ default: m.TripMap })));

type Tab = "itinerary" | "map" | "budget" | "bookings";

const STATUS_STYLE: Record<string, string> = {
  draft: "bg-stone-200 text-stone-700",
  approved: "bg-sky-100 text-sky-800",
  booked: "bg-teal-100 text-teal-800",
  cancelled: "bg-red-100 text-red-800",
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

  const send = useCallback(async (text: string) => {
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
      });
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
  const travellers = plan ? plan.request.travellers.adults + plan.request.travellers.children + plan.request.travellers.seniors : 0;

  return (
    <div className="flex h-screen flex-col">
      <header className="flex items-center justify-between gap-4 border-b border-stone-200 bg-white px-5 py-3">
        <div className="flex items-center gap-3">
          <span className="text-xl">🧭</span>
          <div>
            <h1 className="text-sm font-semibold leading-tight">Trip Planner</h1>
            <p className="text-xs text-stone-500">Plans, books and looks after one trip in India</p>
          </div>
        </div>
        {plan && turn?.map && (
          <div className="hidden items-center gap-3 text-sm md:flex">
            <span className="font-semibold">{turn.map.origin.name} → {turn.map.destination.name}</span>
            {plan.request.start_date && plan.request.end_date && (
              <span className="text-stone-500">{day(plan.request.start_date)} – {day(plan.request.end_date)}</span>
            )}
            <span className="text-stone-500">{travellers} {travellers === 1 ? "traveller" : "travellers"}</span>
            <span className="font-semibold tabular-nums">{inr(plan.costs.total)}</span>
            <span className="rounded bg-stone-100 px-1.5 py-0.5 text-xs">v{plan.version}</span>
            <span className={`rounded px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[turn.status]}`}>{turn.status}</span>
          </div>
        )}
        <button onClick={newTrip} disabled={busy}
          className="rounded-lg border border-stone-300 px-3 py-1.5 text-sm hover:border-stone-500 disabled:opacity-40">
          New trip
        </button>
      </header>

      <main className="flex min-h-0 flex-1 flex-col lg:flex-row">
        <section className="flex min-h-0 flex-1 flex-col border-stone-200 lg:max-w-[520px] lg:border-r">
          <Chat messages={messages} busy={busy} live={live} pending={turn?.pending ?? null}
            awaitingApproval={!!turn?.awaiting_approval} onSend={send} />
        </section>

        <section className="flex min-h-0 flex-1 flex-col bg-stone-50">
          {plan ? (
            <>
              <nav className="flex gap-1 border-b border-stone-200 bg-white px-4">
                {(["itinerary", "map", "budget", "bookings"] as Tab[]).map((t) => (
                  <button key={t} onClick={() => setTab(t)}
                    className={`border-b-2 px-3 py-2.5 text-sm capitalize ${tab === t ? "border-teal-700 font-medium text-teal-800" : "border-transparent text-stone-500 hover:text-stone-800"}`}>
                    {t}
                    {t === "bookings" && turn!.bookings.length > 0 && (
                      <span className="ml-1 rounded-full bg-teal-700 px-1.5 text-xs text-white">{turn!.bookings.length}</span>
                    )}
                  </button>
                ))}
              </nav>
              <div className="min-h-0 flex-1 overflow-y-auto p-5">
                {tab === "itinerary" && <Itinerary plan={plan} changes={turn!.changes} />}
                {tab === "map" && turn!.map && (
                  <Suspense fallback={<p className="text-sm text-stone-500">Loading map…</p>}>
                    <TripMap key={`${turn!.thread_id}-${plan.version}`} data={turn!.map} />
                  </Suspense>
                )}
                {tab === "budget" && <Budget plan={plan} bookings={turn!.bookings} />}
                {tab === "bookings" && (
                  <Bookings turn={turn!} demo={demo} busy={busy} refreshKey={refreshKey} onDisrupt={onDisrupt} />
                )}
              </div>
            </>
          ) : (
            <div className="m-auto max-w-sm p-8 text-center text-sm text-stone-500">
              <div className="mb-3 text-3xl">🗺️</div>
              Your plan will appear here: journeys, hotel, a day-by-day itinerary on a map, the budget,
              and your bookings once you approve.
            </div>
          )}
        </section>
      </main>
    </div>
  );
}
