import type { Stage, TripState } from "../api";
import { day, inr, MODE_ICON, time } from "../format";

const STEPS: { stage: Stage; label: string }[] = [
  { stage: "details", label: "Trip details" }, { stage: "transport", label: "Transport" },
  { stage: "hotel", label: "Hotel" }, { stage: "budget", label: "Budget" },
  { stage: "itinerary", label: "Itinerary" }, { stage: "review", label: "Review" }, { stage: "booked", label: "Booked" },
];

/** Where the booking stands: one step per stage of the workflow. */
export function Stepper({ stage }: { stage: Stage }) {
  const at = STEPS.findIndex((s) => s.stage === stage);
  return (
    <ol className="flex flex-wrap items-center gap-x-1 gap-y-2 text-xs">
      {STEPS.map((s, i) => (
        <li key={s.stage} className="flex items-center gap-1">
          <span className={`flex h-5 w-5 items-center justify-center rounded-full text-[11px] font-semibold ${
            i < at ? "bg-teal-700 text-white" : i === at ? "bg-orange-500 text-white" : "bg-slate-200 text-slate-500"}`}>
            {i < at ? "✓" : i + 1}
          </span>
          <span className={i === at ? "font-semibold text-slate-900" : "text-slate-500"}>{s.label}</span>
          {i < STEPS.length - 1 && <span className="mx-1 h-px w-4 bg-slate-300" />}
        </li>
      ))}
    </ol>
  );
}

/** Running summary of what has been chosen so far. */
export function TripSummary({ state }: { state: TripState }) {
  const d = state.details;
  const rows: [string, string | null][] = [
    ["Route", d.destination_name ? `${d.origin_name ?? "?"} → ${d.destination_name}` : null],
    ["Dates", d.start_date && d.end_date ? `${day(d.start_date)} – ${day(d.end_date)}` : null],
    ["Travellers", d.travellers ? String(d.travellers) : null],
    ["Budget", d.budget ? inr(d.budget) : null],
    ["Outbound", state.outbound ? `${MODE_ICON[state.outbound.mode]} ${state.outbound.operator} ${time(state.outbound.depart)}` : null],
    ["Return", state.inbound ? `${MODE_ICON[state.inbound.mode]} ${state.inbound.operator} ${time(state.inbound.depart)}` : null],
    ["Hotel", state.hotel ? state.hotel.name : null],
  ];
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 text-sm shadow-sm">
      <h3 className="mb-2 font-semibold text-slate-900">Your trip</h3>
      <dl className="space-y-1">
        {rows.filter(([, v]) => v).map(([k, v]) => (
          <div key={k} className="flex justify-between gap-3">
            <dt className="text-slate-500">{k}</dt><dd className="truncate text-right font-medium text-slate-800">{v}</dd>
          </div>
        ))}
      </dl>
      {d.interests.length > 0 && <p className="mt-2 text-xs capitalize text-slate-500">Likes: {d.interests.join(", ")}</p>}
      {state.budget && (
        <div className="mt-3 flex justify-between border-t border-slate-200 pt-2 font-semibold">
          <span>Total</span><span className="tabular-nums">{inr(state.budget.total)}</span>
        </div>
      )}
    </div>
  );
}
