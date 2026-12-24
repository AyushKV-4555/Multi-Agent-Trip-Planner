import { useEffect, useState } from "react";
import { getCities, getPreferences, type ChatInput, type City, type Mode } from "../api";

const EXAMPLES = [
  "Mumbai se Goa 10 se 14 Feb, hum 2 log, budget 60k, beaches aur seafood",
  "Jaipur from Delhi, 5 to 8 March, family of 4, vegetarian, heritage and food",
  "A 3-night Manali trip from Delhi next month for 3 friends, adventure",
];
const MODES: { id: Mode | ""; label: string }[] = [
  { id: "", label: "Ask me" }, { id: "flight", label: "✈️ Flight" }, { id: "train", label: "🚆 Train" },
  { id: "bus", label: "🚌 Bus" },
];
const INTERESTS = ["beaches", "heritage", "food", "nature", "adventure", "spiritual", "shopping", "nightlife"];

/** The search box of a booking site. The form goes to the planner as structured fields (no AI
 *  needed to read it); the text box is understood by the LLM, English or Hinglish. */
export function SearchForm({ onSubmit, busy }: { onSubmit: (input: ChatInput) => void; busy: boolean }) {
  const [cities, setCities] = useState<City[]>([]);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [depart, setDepart] = useState("");
  const [ret, setRet] = useState("");
  const [travellers, setTravellers] = useState(2);
  const [budget, setBudget] = useState("");
  const [mode, setMode] = useState<Mode | "">("");
  const [interests, setInterests] = useState<string[]>([]);
  const [free, setFree] = useState("");

  useEffect(() => {
    getCities().then(setCities).catch(() => {});
    getPreferences().then((p) => {  // remembered from the last booking
      if (p.home_city_name) setFrom((f) => f || p.home_city_name!);
      if (p.interests?.length) setInterests((i) => (i.length ? i : p.interests));
    }).catch(() => {});
  }, []);

  const ready = from.trim() && to.trim() && depart && ret && ret > depart && !busy;
  const toggle = (i: string) => setInterests((xs) => (xs.includes(i) ? xs.filter((x) => x !== i) : [...xs, i]));

  const submit = () => {
    if (!ready) return;
    onSubmit({ form: {
      origin: from.trim(), destination: to.trim(), start_date: depart, end_date: ret, travellers, interests,
      ...(budget ? { budget: Number(budget) } : {}), ...(mode ? { mode } : {}),
    } });
  };

  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <section className="bg-gradient-to-b from-slate-900 to-teal-900 px-4 pb-24 pt-10 text-white">
        <div className="mx-auto max-w-5xl">
          <h2 className="text-2xl font-semibold md:text-3xl">Plan and book your trip across India</h2>
          <p className="mt-1 text-sm text-teal-100">
            Transport, hotel, budget and a day-by-day plan for 56 destinations. You choose at every step;
            nothing is booked until you confirm.
          </p>
        </div>
      </section>

      <div className="mx-auto -mt-20 max-w-5xl px-4">
        <form className="rounded-xl bg-white p-5 shadow-lg ring-1 ring-slate-200"
          onSubmit={(e) => { e.preventDefault(); submit(); }}>
          <div className="mb-4 flex flex-wrap items-center gap-1 text-xs text-slate-500">
            Travel by
            {MODES.map((m) => (
              <button type="button" key={m.id} onClick={() => setMode(m.id)}
                className={`rounded-full border px-2.5 py-0.5 ${mode === m.id ? "border-teal-700 bg-teal-50 text-teal-800" : "border-slate-300 text-slate-600 hover:border-slate-400"}`}>
                {m.label}
              </button>
            ))}
          </div>

          <div className="grid gap-3 md:grid-cols-[1fr_auto_1fr_0.8fr_0.8fr]">
            <Field label="From">
              <input list="tp-cities" value={from} onChange={(e) => setFrom(e.target.value)} placeholder="City"
                className="w-full bg-transparent text-base font-semibold outline-none placeholder:font-normal placeholder:text-slate-400" />
            </Field>
            <button type="button" onClick={() => { setFrom(to); setTo(from); }} title="Swap"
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
            <Field label="Return">
              <input type="date" value={ret} min={depart || undefined} onChange={(e) => setRet(e.target.value)}
                className="w-full bg-transparent text-sm font-semibold outline-none" />
            </Field>
          </div>
          <datalist id="tp-cities">
            {cities.map((c) => <option key={c.id} value={c.name}>{c.state}</option>)}
          </datalist>

          <div className="mt-3 grid gap-3 md:grid-cols-[1fr_1fr_auto]">
            <Field label="Travellers"><Stepper value={travellers} min={1} max={9} onChange={setTravellers} /></Field>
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

          <div className="mt-3 flex flex-wrap items-center gap-1.5 text-xs text-slate-500">
            Interests
            {INTERESTS.map((i) => (
              <button type="button" key={i} onClick={() => toggle(i)}
                className={`rounded-full border px-2.5 py-0.5 capitalize ${interests.includes(i) ? "border-teal-700 bg-teal-50 text-teal-800" : "border-slate-300 text-slate-600 hover:border-slate-400"}`}>
                {i}
              </button>
            ))}
          </div>
        </form>

        <div className="mx-auto mt-8 max-w-3xl pb-10">
          <p className="text-center text-xs font-medium uppercase tracking-wide text-slate-500">
            Or describe the trip in your own words (English or Hinglish)
          </p>
          <form className="mt-2 flex gap-2" onSubmit={(e) => { e.preventDefault(); if (free.trim() && !busy) onSubmit({ text: free.trim() }); }}>
            <input value={free} onChange={(e) => setFree(e.target.value)} maxLength={2000}
              placeholder="e.g. Udaipur from Ahmedabad next weekend for two, budget 25k"
              className="flex-1 rounded-lg border border-slate-300 bg-white px-3 py-2.5 text-sm outline-none focus:border-teal-600" />
            <button disabled={!free.trim() || busy}
              className="rounded-lg bg-slate-900 px-5 text-sm font-medium text-white disabled:opacity-40">Plan</button>
          </form>
          <div className="mt-3 flex flex-wrap justify-center gap-2">
            {EXAMPLES.map((e) => (
              <button key={e} onClick={() => onSubmit({ text: e })} disabled={busy}
                className="rounded-full border border-slate-200 bg-white px-3 py-1 text-xs text-slate-600 hover:border-teal-600 hover:text-teal-800">
                {e}
              </button>
            ))}
          </div>
          <div className="mt-10 grid gap-4 text-sm text-slate-600 sm:grid-cols-3">
            {[
              ["🧭", "You decide", "Choose the travel mode, each journey and the hotel from real options."],
              ["💰", "On budget", "See every cost up front; if it's over, get a cheaper combination."],
              ["🗓️", "Day by day", "A plan built around your interests, the weather and opening hours."],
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

function Field({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block rounded-lg border border-slate-300 px-3 py-2 focus-within:border-teal-600">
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
