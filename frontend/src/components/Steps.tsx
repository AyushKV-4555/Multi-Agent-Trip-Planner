import { useState } from "react";
import type { Budget, ChatInput, Hotel, ModeCard, Pending, Transport, TripState } from "../api";
import { day, duration, inr, MODE_ICON, MODE_LABEL, nextDay, time } from "../format";
import { ItineraryView, TipsPanel, WeatherPanel } from "./Itinerary";

type Send = (input: ChatInput) => void;
const choose = (send: Send, choice: Record<string, unknown>) => send({ choice });

/** The step the traveller is on, drawn from the graph's pending interrupt. */
export function StepPanel({ state, busy, send }: { state: TripState; busy: boolean; send: Send }) {
  const p = state.pending;
  const travellers = state.details.travellers ?? 1;
  return (
    <div className={busy ? "pointer-events-none opacity-60 transition-opacity" : "transition-opacity"}>
      {p && <h2 className="mb-4 text-lg font-semibold text-slate-900">{p.message}</h2>}
      {p?.kind === "details" && <DetailsStep send={send} />}
      {p?.kind === "mode" && <ModeStep pending={p} send={send} />}
      {p?.kind === "transport" && <TransportStep pending={p} travellers={travellers} send={send} />}
      {p?.kind === "hotel" && <HotelStep pending={p} send={send} />}
      {p?.kind === "budget" && <BudgetStep pending={p} send={send} />}
      {p?.kind === "review" && <ReviewStep state={state} warnings={p.warnings} send={send} />}
      {!p && state.booking && <BookedStep state={state} />}
    </div>
  );
}

function DetailsStep({ send }: { send: Send }) {
  const [text, setText] = useState("");
  return (
    <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (text.trim()) { send({ text: text.trim() }); setText(""); } }}>
      <input autoFocus value={text} onChange={(e) => setText(e.target.value)} maxLength={2000}
        placeholder="e.g. from Pune, 12 to 15 March, 3 of us, around 45k"
        className="flex-1 rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm outline-none focus:border-teal-600" />
      <button className="rounded-lg bg-teal-700 px-5 text-sm font-medium text-white disabled:opacity-40" disabled={!text.trim()}>
        Send
      </button>
    </form>
  );
}

function ModeStep({ pending, send }: { pending: Extract<Pending, { kind: "mode" }>; send: Send }) {
  return (
    <div className="grid gap-4 sm:grid-cols-3">
      {pending.cards.map((c) => <ModeTile key={c.mode} card={c} usual={pending.preferred === c.mode}
        onPick={() => choose(send, { mode: c.mode })} />)}
    </div>
  );
}

function ModeTile({ card, usual, onPick }: { card: ModeCard; usual: boolean; onPick: () => void }) {
  return (
    <button onClick={onPick} disabled={!card.available}
      className="relative flex flex-col rounded-xl border border-slate-200 bg-white p-5 text-left shadow-sm transition hover:border-teal-600 hover:shadow disabled:cursor-not-allowed disabled:bg-slate-50 disabled:opacity-70 disabled:hover:border-slate-200">
      {usual && <span className="absolute right-3 top-3 rounded-full bg-teal-50 px-2 py-0.5 text-[11px] font-medium text-teal-800">Your usual</span>}
      <span className="text-3xl">{MODE_ICON[card.mode]}</span>
      <span className="mt-2 text-lg font-semibold text-slate-900">{MODE_LABEL[card.mode]}</span>
      {card.available ? (
        <>
          <span className="mt-1 text-sm text-slate-600">from <b className="tabular-nums text-slate-900">{inr(card.from_price!)}</b> per person</span>
          <span className="text-xs text-slate-500">{card.count} options · fastest {duration(card.fastest_min!)}</span>
        </>
      ) : (
        <span className="mt-1 text-sm text-rose-700">{card.reason}</span>
      )}
    </button>
  );
}

function TransportStep({ pending, travellers, send }: {
  pending: Extract<Pending, { kind: "transport" }>; travellers: number; send: Send;
}) {
  return (
    <div className="space-y-3">
      {pending.options.map((t) => <JourneyCard key={t.id} t={t} travellers={travellers}
        onPick={() => choose(send, { option_id: t.id })} />)}
      <button onClick={() => choose(send, { action: "change_mode" })}
        className="text-sm text-slate-600 underline-offset-2 hover:text-teal-800 hover:underline">
        Choose a different travel mode
      </button>
    </div>
  );
}

export function JourneyCard({ t, travellers, onPick }: { t: Transport; travellers: number; onPick?: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-4 rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="w-44">
        <div className="font-semibold text-slate-900">{MODE_ICON[t.mode]} {t.operator}</div>
        <div className="text-xs text-slate-500">{t.number} · {t.travel_class}</div>
      </div>
      <div className="flex flex-1 items-center gap-3">
        <div className="text-right">
          <div className="text-lg font-bold tabular-nums">{time(t.depart)}</div>
          <div className="max-w-36 truncate text-xs text-slate-500" title={t.from_point}>{t.from_point}</div>
        </div>
        <div className="flex-1 text-center text-xs text-slate-500">
          {duration(t.duration_min)}
          <div className="my-0.5 h-px bg-slate-300" />
          {day(t.depart)}
        </div>
        <div>
          <div className="text-lg font-bold tabular-nums">{time(t.arrive)}<sup className="ml-0.5 text-[10px] text-rose-600">{nextDay(t.depart, t.arrive)}</sup></div>
          <div className="max-w-36 truncate text-xs text-slate-500" title={t.to_point}>{t.to_point}</div>
        </div>
      </div>
      <div className="w-32 text-right">
        <div className="text-lg font-bold tabular-nums">{inr(t.price)}</div>
        <div className="text-[11px] text-slate-500">per person{travellers > 1 ? ` · ${inr(t.price * travellers)} total` : ""}</div>
      </div>
      {onPick && (
        <button onClick={onPick} className="rounded-lg bg-orange-500 px-5 py-2 text-sm font-semibold text-white hover:bg-orange-600">
          Select
        </button>
      )}
      {t.transfer_note && <p className="basis-full text-xs text-amber-800">🚕 {t.transfer_note}</p>}
    </div>
  );
}

function HotelStep({ pending, send }: { pending: Extract<Pending, { kind: "hotel" }>; send: Send }) {
  return (
    <div className="grid gap-3 md:grid-cols-2">
      {pending.options.map((h, i) => <HotelCard key={h.id} h={h} nights={pending.nights} best={i === 0}
        onPick={() => choose(send, { option_id: h.id })} />)}
    </div>
  );
}

export function HotelCard({ h, nights, best, onPick }: { h: Hotel; nights: number; best?: boolean; onPick?: () => void }) {
  return (
    <div className="flex flex-col rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="font-semibold text-slate-900">{h.name}</div>
          <div className="text-xs text-slate-500">{"★".repeat(h.stars)} · {h.area} · <span className="capitalize">{h.tier}</span></div>
        </div>
        <span className="rounded-md bg-teal-700 px-1.5 py-0.5 text-sm font-semibold text-white">{h.rating.toFixed(1)}</span>
      </div>
      <div className="mt-2 flex flex-wrap gap-1">
        {best && <span className="rounded-full bg-orange-100 px-2 py-0.5 text-[11px] font-medium text-orange-800">Best match</span>}
        {h.amenities.map((a) => <span key={a} className="rounded-full bg-slate-100 px-2 py-0.5 text-[11px] capitalize text-slate-600">{a.replace("_", " ")}</span>)}
      </div>
      <div className="mt-3 flex items-end justify-between">
        <div className="text-xs text-slate-500">
          {h.rooms} room{h.rooms > 1 ? "s" : ""} (up to {h.max_guests} guests each)
          <div><b className="text-base tabular-nums text-slate-900">{inr(h.price_per_night)}</b> per room / night</div>
          <div>{inr(h.price_per_night * h.rooms * nights)} for {nights} night{nights > 1 ? "s" : ""}</div>
        </div>
        {onPick && (
          <button onClick={onPick} className="rounded-lg bg-orange-500 px-5 py-2 text-sm font-semibold text-white hover:bg-orange-600">
            Select
          </button>
        )}
      </div>
    </div>
  );
}

export function BudgetBreakdown({ b }: { b: Budget }) {
  const rows: [string, number][] = [
    ["Transport (both ways)", b.transport], [`Hotel (${b.nights} night${b.nights > 1 ? "s" : ""})`, b.hotel],
    ["Food (estimate)", b.food], ["Local transport (estimate)", b.local_transport],
  ];
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <h3 className="mb-2 font-semibold text-slate-900">Budget</h3>
      <table className="w-full text-sm">
        <tbody>
          {rows.map(([label, n]) => (
            <tr key={label}><td className="py-0.5 text-slate-600">{label}</td><td className="text-right tabular-nums">{inr(n)}</td></tr>
          ))}
          <tr className="border-t border-slate-200 font-semibold">
            <td className="pt-1.5">Total</td><td className="pt-1.5 text-right tabular-nums">{inr(b.total)}</td>
          </tr>
          {b.budget != null && (
            <tr className={b.over_by ? "text-rose-700" : "text-teal-700"}>
              <td>Your budget {inr(b.budget)}</td>
              <td className="text-right">{b.over_by ? `${inr(b.over_by)} over` : `${inr(b.budget - b.total)} left`}</td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  );
}

function BudgetStep({ pending, send }: { pending: Extract<Pending, { kind: "budget" }>; send: Send }) {
  const s = pending.suggestion;
  return (
    <div className="grid gap-4 md:grid-cols-2">
      <div>
        <p className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-500">Your selection</p>
        <BudgetBreakdown b={pending.budget} />
      </div>
      <div>
        <p className="mb-2 text-xs font-medium uppercase tracking-wide text-slate-500">
          {s ? "Cheaper combination that fits" : "Options"}
        </p>
        {s ? (
          <div className="rounded-xl border-2 border-teal-600 bg-white p-4 shadow-sm">
            <ul className="space-y-1 text-sm text-slate-700">
              {s.changes.map((c) => <li key={c}>• {c}</li>)}
            </ul>
            <p className="mt-3 text-sm">New total <b className="tabular-nums">{inr(s.budget.total)}</b>
              <span className="ml-2 rounded-full bg-teal-50 px-2 py-0.5 text-xs font-medium text-teal-800">save {inr(s.saving)}</span></p>
            <button onClick={() => choose(send, { action: "accept" })}
              className="mt-3 w-full rounded-lg bg-orange-500 py-2 text-sm font-semibold text-white hover:bg-orange-600">
              Use this combination
            </button>
          </div>
        ) : (
          <div className="rounded-xl border border-slate-200 bg-white p-4 text-sm text-slate-600 shadow-sm">
            The cheapest possible trip on these dates costs <b className="tabular-nums">{inr(pending.lowest)}</b>.
            You can also tell me in the chat to shorten the trip or change the dates.
          </div>
        )}
        <div className="mt-3 flex flex-wrap gap-2">
          <button onClick={() => choose(send, { action: "increase", amount: pending.budget.total })}
            className="rounded-lg border border-teal-700 bg-white px-4 py-2 text-sm font-medium text-teal-800 hover:bg-teal-50">
            Raise budget to {inr(pending.budget.total)}
          </button>
          <button onClick={() => choose(send, { action: "keep" })}
            className="rounded-lg px-3 py-2 text-sm text-slate-600 hover:text-teal-800 hover:underline">
            Keep my plan anyway
          </button>
        </div>
      </div>
    </div>
  );
}

function TripPlan({ state }: { state: TripState }) {
  const travellers = state.details.travellers ?? 1;
  return (
    <div className="space-y-4">
      <div className="space-y-2">
        <h3 className="font-semibold text-slate-900">Journeys</h3>
        {state.outbound && <JourneyCard t={state.outbound} travellers={travellers} />}
        {state.inbound && <JourneyCard t={state.inbound} travellers={travellers} />}
      </div>
      <div className="grid gap-4 md:grid-cols-2">
        {state.hotel && state.budget && (
          <div className="space-y-2">
            <h3 className="font-semibold text-slate-900">Stay</h3>
            <HotelCard h={state.hotel} nights={state.budget.nights} />
          </div>
        )}
        {state.budget && <div className="space-y-2"><h3 className="font-semibold text-slate-900">Costs</h3><BudgetBreakdown b={state.budget} /></div>}
      </div>
      {state.weather && <WeatherPanel w={state.weather} />}
      {state.itinerary && <ItineraryView it={state.itinerary} weather={state.weather} />}
      {state.itinerary && <TipsPanel tips={state.itinerary.tips} sources={state.knowledge} />}
    </div>
  );
}

function ReviewStep({ state, warnings, send }: { state: TripState; warnings: string[]; send: Send }) {
  return (
    <div className="space-y-4">
      {warnings.length > 0 && (
        <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900">
          {warnings.map((w) => <p key={w}>⚠️ {w}</p>)}
        </div>
      )}
      <TripPlan state={state} />
      <div className="sticky bottom-0 flex flex-wrap items-center gap-3 rounded-xl border border-slate-200 bg-white/95 p-4 shadow-lg backdrop-blur">
        <div className="mr-auto">
          <div className="text-xs text-slate-500">Total for {state.details.travellers} traveller(s)</div>
          <div className="text-xl font-bold tabular-nums">{inr(state.budget?.total ?? 0)}</div>
        </div>
        <button onClick={() => choose(send, { action: "change_transport" })} className="rounded-lg px-3 py-2 text-sm text-slate-600 hover:text-teal-800 hover:underline">Change transport</button>
        <button onClick={() => choose(send, { action: "change_hotel" })} className="rounded-lg px-3 py-2 text-sm text-slate-600 hover:text-teal-800 hover:underline">Change hotel</button>
        <button onClick={() => choose(send, { action: "confirm" })}
          className="rounded-lg bg-orange-500 px-6 py-2.5 text-sm font-semibold text-white hover:bg-orange-600">
          Confirm booking
        </button>
      </div>
    </div>
  );
}

function BookedStep({ state }: { state: TripState }) {
  const b = state.booking!;
  const cancelled = b.status === "cancelled";
  return (
    <div className="space-y-4">
      <div className={`rounded-xl p-5 text-white shadow ${cancelled ? "bg-slate-500" : "bg-teal-700"}`}>
        <div className="text-sm opacity-80">{cancelled ? "Booking cancelled" : "Booking confirmed"}</div>
        <div className="text-2xl font-bold tracking-wide">{b.id}</div>
        <div className="mt-1 text-sm">
          {state.details.origin_name} → {state.details.destination_name} · {day(b.start_date)} – {day(b.end_date)} · {inr(b.total)}
        </div>
      </div>
      <TripPlan state={state} />
    </div>
  );
}
