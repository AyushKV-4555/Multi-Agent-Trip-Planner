import type { Booking, TripPlan } from "../api";
import { inr } from "../format";

const PARTS = [
  { key: "outbound", label: "Travel there", colour: "#0f766e" },
  { key: "return_", label: "Travel back", colour: "#14b8a6" },
  { key: "stay", label: "Hotel", colour: "#c2410c" },
  { key: "activities", label: "Entry fees", colour: "#7c3aed" },
  { key: "daily_expenses", label: "Food & local transport (est.)", colour: "#a8a29e" },
] as const;

export function Budget({ plan, bookings }: { plan: TripPlan; bookings: Booking[] }) {
  const c = plan.costs;
  // 5% headroom so the budget marker stays visible when the budget is the larger figure.
  const scale = Math.max(c.total, c.budget ?? 0) * 1.05 || 1;
  const paid = bookings.reduce((s, b) => s + b.amount, 0);
  const people = plan.request.travellers.adults + plan.request.travellers.children + plan.request.travellers.seniors;
  const nights = plan.stay ? Math.round((Date.parse(plan.stay.check_out) - Date.parse(plan.stay.check_in)) / 86400000) : 0;

  return (
    <div className="space-y-5">
      <div className="grid grid-cols-3 gap-3">
        <Stat label="Estimated total" value={inr(c.total)} />
        <Stat label="Budget" value={c.budget ? inr(c.budget) : "none set"} />
        <Stat label={c.remaining !== null && c.remaining < 0 ? "Over budget" : "Left over"}
          value={c.remaining === null ? "—" : inr(Math.abs(c.remaining))}
          tone={c.remaining !== null && c.remaining < 0 ? "bad" : "good"} />
      </div>

      <div>
        <div className="relative h-8 w-full overflow-hidden rounded-lg bg-stone-100">
          <div className="flex h-full">
            {PARTS.map((p) => (
              <div key={p.key} title={`${p.label}: ${inr(c[p.key])}`}
                style={{ width: `${(c[p.key] / scale) * 100}%`, background: p.colour }} />
            ))}
          </div>
          {c.budget && (
            <div className="absolute inset-y-0 border-r-2 border-dashed border-stone-800"
              style={{ left: `${(c.budget / scale) * 100}%` }} title={`Budget ${inr(c.budget)}`} />
          )}
        </div>
        {c.budget && <div className="mt-1 text-right text-xs text-stone-500">dashed line = budget</div>}
      </div>

      <table className="w-full text-sm">
        <tbody>
          {PARTS.map((p) => (
            <tr key={p.key} className="border-b border-stone-100">
              <td className="py-1.5"><span className="mr-2 inline-block h-3 w-3 rounded-sm align-middle" style={{ background: p.colour }} />{p.label}</td>
              <td className="py-1.5 text-right tabular-nums">{inr(c[p.key])}</td>
              <td className="py-1.5 pl-3 text-right text-xs text-stone-400 tabular-nums">{Math.round((c[p.key] / (c.total || 1)) * 100)}%</td>
            </tr>
          ))}
          <tr className="font-semibold">
            <td className="py-2">Total</td>
            <td className="py-2 text-right tabular-nums">{inr(c.total)}</td>
            <td />
          </tr>
        </tbody>
      </table>

      <div className="grid grid-cols-2 gap-3 text-sm">
        <Stat label="Per person" value={inr(c.total / Math.max(people, 1))} small />
        {nights > 0 && plan.stay && <Stat label="Hotel per night" value={inr(plan.stay.total_cost / nights)} small />}
        {paid > 0 && <Stat label="Paid at booking" value={inr(paid)} small />}
        {paid > 0 && <Stat label="Pay during the trip (est.)" value={inr(Math.max(c.total - paid, 0))} small />}
      </div>
    </div>
  );
}

function Stat({ label, value, tone, small }: { label: string; value: string; tone?: "good" | "bad"; small?: boolean }) {
  return (
    <div className="rounded-xl border border-stone-200 bg-white p-3">
      <div className="text-xs text-stone-500">{label}</div>
      <div className={`${small ? "text-base" : "text-xl"} font-semibold tabular-nums ${tone === "bad" ? "text-red-700" : tone === "good" ? "text-teal-700" : ""}`}>{value}</div>
    </div>
  );
}
