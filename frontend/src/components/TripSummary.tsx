import { travellerCount, type Journey, type Stage, type Turn } from "../api";
import { day, duration, inr, MODE_ICON, time } from "../format";

const STEPS = [
  { id: "details", label: "Trip details" },
  { id: "outbound", label: "Travel there" },
  { id: "return", label: "Travel back" },
  { id: "stay", label: "Hotel & plan" },
  { id: "review", label: "Review & book" },
  { id: "booked", label: "Booked" },
] as const;

function position(stage: Stage, hasPlan: boolean): number {
  switch (stage) {
    case "details": case "plan_mode": return 0;
    case "outbound": return 1;
    case "return": return 2;
    case "review": return hasPlan ? 4 : 3;
    case "booked": return 5;
  }
}

/** Where the booking stands, like the progress bar of a booking site. */
export function Stepper({ turn, oneWay }: { turn: Turn | null; oneWay: boolean }) {
  const at = position(turn?.stage ?? "details", !!turn?.plan);
  const steps = STEPS.filter((s) => !(oneWay && s.id === "return"));
  return (
    <ol className="flex items-center gap-1 overflow-x-auto border-b border-slate-200 bg-white px-5 py-2.5 text-xs">
      {steps.map((s, i) => {
        const idx = STEPS.findIndex((x) => x.id === s.id);
        const done = idx < at || (idx === at && s.id === "booked");
        const current = idx === at && !done;
        return (
          <li key={s.id} className="flex shrink-0 items-center gap-1">
            {i > 0 && <span className={`mx-1 h-px w-6 md:w-10 ${done || current ? "bg-teal-600" : "bg-slate-300"}`} />}
            <span className={`flex h-5 w-5 items-center justify-center rounded-full text-[10px] font-semibold ${done ? "bg-teal-600 text-white" : current ? "border-2 border-teal-600 text-teal-700" : "border border-slate-300 text-slate-400"}`}>
              {done ? "✓" : i + 1}
            </span>
            <span className={current ? "font-semibold text-slate-900" : done ? "text-slate-700" : "text-slate-400"}>{s.label}</span>
          </li>
        );
      })}
    </ol>
  );
}

function JourneyLine({ label, j }: { label: string; j: Journey | null | undefined }) {
  if (!j) {
    return (
      <div className="flex items-center justify-between py-2 text-sm">
        <span className="text-slate-500">{label}</span>
        <span className="text-xs text-slate-400">Not chosen yet</span>
      </div>
    );
  }
  const main = j.legs.filter((l) => l.mode !== "cab");
  return (
    <div className="py-2 text-sm">
      <div className="flex items-center justify-between">
        <span className="text-slate-500">{label}</span>
        <span className="font-semibold tabular-nums">{inr(j.total_cost)}</span>
      </div>
      <div className="mt-0.5 text-xs text-slate-600">
        {MODE_ICON[j.main_mode]} {main.map((l) => l.carrier).join(" + ")}
      </div>
      <div className="text-xs text-slate-500">
        {day(j.departure)} · {time(j.departure)} → {time(j.arrival)} · {duration(j.door_to_door_minutes)}
        {main[0]?.availability && ` · ${main[0].availability}`}
      </div>
    </div>
  );
}

/** "Your trip": what is chosen so far and what it costs, always in view. */
export function TripSummary({ turn }: { turn: Turn }) {
  const plan = turn.plan;
  const out = plan?.outbound ?? turn.selected?.outbound;
  const back = plan?.return_journey ?? turn.selected?.return;
  const r = turn.request ?? plan?.request;
  const n = travellerCount(r);
  const route = turn.route;
  const chosen = (out?.total_cost ?? 0) + (back?.total_cost ?? 0) + (plan?.stay?.total_cost ?? 0);
  // A plan that couldn't be costed (no hotel yet) has a zero total: show what is chosen.
  const costed = !!plan && plan.costs.total > 0;
  return (
    <div className="border-b border-slate-200 bg-white px-4 py-3">
      <div className="flex items-baseline justify-between">
        <h3 className="text-sm font-semibold text-slate-900">Your trip</h3>
        {plan && <span className="text-[11px] text-slate-500">plan v{plan.version}</span>}
      </div>
      {route && <div className="text-xs text-slate-500">{route}{r?.start_date && ` · ${day(r.start_date)}${r.end_date ? ` – ${day(r.end_date)}` : ""}`}
        {n > 0 && ` · ${n} traveller${n > 1 ? "s" : ""}`}</div>}
      <div className="mt-1 divide-y divide-slate-100">
        <JourneyLine label="Travel there" j={out} />
        {!(r?.one_way || (r && !r.end_date)) && <JourneyLine label="Travel back" j={back} />}
        {plan?.stay && (
          <div className="flex items-center justify-between py-2 text-sm">
            <span className="min-w-0 text-slate-500">
              Hotel <span className="block truncate text-xs text-slate-600">{plan.stay.hotel.name} · {plan.stay.hotel.stars}★</span>
            </span>
            <span className="font-semibold tabular-nums">{inr(plan.stay.total_cost)}</span>
          </div>
        )}
      </div>
      <div className="mt-1 flex items-center justify-between border-t border-slate-200 pt-2 text-sm">
        <span className="font-medium">{costed ? "Trip total (est.)" : "Chosen so far"}</span>
        <span className="text-base font-bold tabular-nums">{inr(costed ? plan!.costs.total : chosen)}</span>
      </div>
      {costed && plan?.costs.budget ? (
        <div className={`text-right text-xs ${plan.costs.remaining !== null && plan.costs.remaining < 0 ? "text-red-600" : "text-emerald-700"}`}>
          {plan.costs.remaining !== null && plan.costs.remaining < 0
            ? `${inr(-plan.costs.remaining)} over your ${inr(plan.costs.budget)} budget`
            : `${inr(plan.costs.remaining ?? 0)} left of ${inr(plan.costs.budget)}`}
        </div>
      ) : null}
    </div>
  );
}
