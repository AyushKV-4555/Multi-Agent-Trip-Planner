import { useEffect, useState } from "react";
import { getCities, type City } from "../api";

const EXAMPLES = [
  "4 days in Goa from Mumbai from 15 Jan, 2 adults, budget 90k",
  "Jaipur from Delhi 5–8 Feb, family of 4 with 2 kids, vegetarian, relaxed pace",
  "Manali from Delhi next weekend, 3 friends, no flights, 15k per person",
];

const MODES = [
  { id: "", label: "Any" },
  { id: "flight", label: "✈️ Flight" },
  { id: "train", label: "🚆 Train" },
  { id: "bus", label: "🚌 Bus" },
];

const longDate = (iso: string) =>
  new Date(`${iso}T12:00:00`).toLocaleDateString("en-GB", { day: "numeric", month: "long", year: "numeric" });

/** The search box of a booking site. It composes the same plain-language request a traveller
 *  could type, so the planner has one way in. */
export function SearchForm({ onSearch, busy }: { onSearch: (text: string) => void; busy: boolean }) {
  const [cities, setCities] = useState<City[]>([]);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [depart, setDepart] = useState("");
  const [ret, setRet] = useState("");
  const [oneWay, setOneWay] = useState(false);
  const [adults, setAdults] = useState(2);
  const [children, setChildren] = useState(0);
  const [budget, setBudget] = useState("");
  const [mode, setMode] = useState("");
  const [free, setFree] = useState("");

  useEffect(() => { getCities().then(setCities).catch(() => {}); }, []);

  const swap = () => { setFrom(to); setTo(from); };
  const ready = from.trim() && to.trim() && depart && (oneWay || ret) && !busy;

  const submit = () => {
    if (!ready) return;
    const people = [`${adults} adult${adults > 1 ? "s" : ""}`,
                    children ? `${children} child${children > 1 ? "ren" : ""}` : ""].filter(Boolean).join(" and ");
    const parts = [
      `Plan a trip from ${from.trim()} to ${to.trim()}`,
      oneWay ? `one way on ${longDate(depart)}` : `from ${longDate(depart)} to ${longDate(ret)}`,
      people,
      budget ? `total budget ₹${Number(budget).toLocaleString("en-IN")}` : "",
      mode ? `I'd prefer to travel by ${mode}` : "",
    ].filter(Boolean);
    onSearch(parts.join(", ") + ".");
  };

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <section className="bg-gradient-to-b from-slate-900 to-teal-900 px-4 pb-24 pt-10 text-white">
        <div className="mx-auto max-w-5xl">
          <h2 className="text-2xl font-semibold md:text-3xl">Plan and book your trip across India</h2>
          <p className="mt-1 text-sm text-teal-100">
            Flights, trains and buses, hotels and a day-by-day plan. You choose each step; nothing is
            booked until you approve.
          </p>
        </div>
      </section>

      <div className="mx-auto -mt-20 max-w-5xl px-4">
        <form className="rounded-xl bg-white p-5 shadow-lg ring-1 ring-slate-200"
          onSubmit={(e) => { e.preventDefault(); submit(); }}>
          <div className="mb-4 flex flex-wrap items-center gap-4 text-sm">
            {[false, true].map((ow) => (
              <label key={String(ow)} className="flex cursor-pointer items-center gap-1.5">
                <input type="radio" checked={oneWay === ow} onChange={() => setOneWay(ow)} className="accent-teal-700" />
                {ow ? "One way" : "Round trip"}
              </label>
            ))}
            <span className="ml-auto flex items-center gap-1 text-xs text-slate-500">
              Travel by
              {MODES.map((m) => (
                <button type="button" key={m.id} onClick={() => setMode(m.id)}
                  className={`rounded-full border px-2.5 py-0.5 ${mode === m.id ? "border-teal-700 bg-teal-50 text-teal-800" : "border-slate-300 text-slate-600 hover:border-slate-400"}`}>
                  {m.label}
                </button>
              ))}
            </span>
          </div>

          <div className="grid gap-3 md:grid-cols-[1fr_auto_1fr_0.8fr_0.8fr]">
            <Field label="From">
              <input list="tp-cities" value={from} onChange={(e) => setFrom(e.target.value)} placeholder="City"
                className="w-full bg-transparent text-base font-semibold outline-none placeholder:font-normal placeholder:text-slate-400" />
            </Field>
            <button type="button" onClick={swap} title="Swap"
              className="self-center justify-self-center rounded-full border border-slate-300 px-2 py-1 text-slate-500 hover:border-teal-600 hover:text-teal-700">
              ⇄
            </button>
            <Field label="To">
              <input list="tp-cities" value={to} onChange={(e) => setTo(e.target.value)} placeholder="City"
                className="w-full bg-transparent text-base font-semibold outline-none placeholder:font-normal placeholder:text-slate-400" />
            </Field>
            <Field label="Departure">
              <input type="date" value={depart} onChange={(e) => setDepart(e.target.value)}
                className="w-full bg-transparent text-sm font-semibold outline-none" />
            </Field>
            <Field label="Return" muted={oneWay}>
              <input type="date" value={oneWay ? "" : ret} disabled={oneWay} min={depart || undefined}
                onChange={(e) => setRet(e.target.value)}
                className="w-full bg-transparent text-sm font-semibold outline-none disabled:text-slate-300" />
            </Field>
          </div>
          <datalist id="tp-cities">
            {cities.map((c) => <option key={c.id} value={c.name}>{c.state}</option>)}
          </datalist>

          <div className="mt-3 grid gap-3 md:grid-cols-[1fr_1fr_1fr_auto]">
            <Field label="Adults (12+)"><Stepper value={adults} min={1} max={9} onChange={setAdults} /></Field>
            <Field label="Children (2–11)"><Stepper value={children} min={0} max={6} onChange={setChildren} /></Field>
            <Field label="Total budget (optional)">
              <div className="flex items-center gap-1 text-base font-semibold">
                <span className="text-slate-400">₹</span>
                <input inputMode="numeric" value={budget} placeholder="e.g. 60000"
                  onChange={(e) => setBudget(e.target.value.replace(/\D/g, "").slice(0, 8))}
                  className="w-full bg-transparent outline-none placeholder:font-normal placeholder:text-slate-400" />
              </div>
            </Field>
            <button disabled={!ready}
              className="rounded-lg bg-orange-500 px-8 py-3 text-base font-semibold text-white shadow-sm hover:bg-orange-600 disabled:cursor-not-allowed disabled:bg-orange-300">
              Search
            </button>
          </div>
        </form>

        <div className="mx-auto mt-8 max-w-3xl pb-10">
          <p className="text-center text-xs font-medium uppercase tracking-wide text-slate-500">
            Or describe the trip in your own words
          </p>
          <form className="mt-2 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (free.trim() && !busy) onSearch(free.trim()); }}>
            <input value={free} onChange={(e) => setFree(e.target.value)} maxLength={2000}
              placeholder="e.g. A relaxed 3-day Udaipur trip from Ahmedabad for two, vegetarian"
              className="flex-1 rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm outline-none focus:border-teal-600" />
            <button disabled={!free.trim() || busy}
              className="rounded-lg bg-slate-900 px-5 text-sm font-medium text-white disabled:opacity-40">Plan</button>
          </form>
          <div className="mt-3 flex flex-wrap justify-center gap-2">
            {EXAMPLES.map((e) => (
              <button key={e} onClick={() => onSearch(e)} disabled={busy}
                className="rounded-full border border-slate-200 bg-white px-3 py-1 text-xs text-slate-600 hover:border-teal-600 hover:text-teal-800">
                {e}
              </button>
            ))}
          </div>
          <div className="mt-10 grid gap-4 text-sm text-slate-600 sm:grid-cols-3">
            {[
              ["🧭", "You decide", "Pick the travel mode, class and the exact journey from live options."],
              ["🛡️", "Clear policies", "Cancellation rules, seat availability and fares before you choose."],
              ["🔁", "Looked after", "Delays and cancellations are handled with rebooking options."],
            ].map(([icon, title, text]) => (
              <div key={title} className="rounded-lg bg-white p-4 ring-1 ring-slate-200">
                <div className="text-xl">{icon}</div>
                <div className="mt-1 font-semibold text-slate-800">{title}</div>
                <p className="mt-0.5 text-xs">{text}</p>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}

function Field({ label, children, muted }: { label: string; children: React.ReactNode; muted?: boolean }) {
  return (
    <label className={`block rounded-lg border border-slate-300 px-3 py-2 focus-within:border-teal-600 ${muted ? "bg-slate-50" : ""}`}>
      <span className="block text-[11px] font-medium uppercase tracking-wide text-slate-500">{label}</span>
      {children}
    </label>
  );
}

function Stepper({ value, min, max, onChange }: { value: number; min: number; max: number; onChange: (n: number) => void }) {
  const btn = "h-6 w-6 rounded-full border border-slate-300 text-slate-600 hover:border-teal-600 disabled:opacity-30";
  return (
    <div className="flex items-center gap-3">
      <button type="button" className={btn} disabled={value <= min} onClick={() => onChange(value - 1)}>−</button>
      <span className="w-4 text-center text-base font-semibold tabular-nums">{value}</span>
      <button type="button" className={btn} disabled={value >= max} onClick={() => onChange(value + 1)}>+</button>
    </div>
  );
}
