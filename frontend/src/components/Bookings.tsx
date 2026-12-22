import { useEffect, useState } from "react";
import { getFaults, getTrip, setFaults, type TripStatus, type Turn } from "../api";
import { inr } from "../format";

const LABEL: Record<string, string> = { outbound: "Outbound", return: "Return", stay: "Hotel" };

const FAULTS: { label: string; hint: string; rules: Record<string, string> }[] = [
  { label: "Price jump", hint: "Hotel 15% dearer at booking", rules: { "price:stay": "+15%" } },
  { label: "Hotel sold out", hint: "Room gone since planning", rules: { "requote:stay": "sold_out" } },
  { label: "Card declined", hint: "Payment fails once", rules: { payment: "declined" } },
  { label: "Confirm fails", hint: "Hotel fails after payment: watch the rollback", rules: { "confirm:stay": "error" } },
];

const DISRUPTIONS = [
  { label: "Outbound cancelled", kind: "cancelled", component: "outbound" },
  { label: "Return delayed 2h 30m", kind: "delayed", component: "return", delay: 150 },
  { label: "Waitlist not confirmed (return)", kind: "waitlist_not_confirmed", component: "return" },
  { label: "Hotel overbooked", kind: "hotel_overbooked", component: "stay" },
];

interface Props {
  turn: Turn;
  demo: boolean;
  busy: boolean;
  refreshKey: number;
  onDisrupt: (kind: string, component: string, delay?: number) => void;
}

export function Bookings({ turn, demo, busy, refreshKey, onDisrupt }: Props) {
  const [trip, setTrip] = useState<TripStatus | null>(null);
  const [rules, setRules] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!turn.trip_id) return;
    getTrip(turn.thread_id).then(setTrip).catch(() => setTrip(null));
  }, [turn.thread_id, turn.trip_id, refreshKey]);
  useEffect(() => {
    if (demo) getFaults().then((f) => setRules(f.rules)).catch(() => {});
  }, [demo, refreshKey]);

  const toggle = async (r: Record<string, string>) => {
    const on = Object.keys(r).every((k) => rules[k] === r[k]);
    const next = { ...rules };
    for (const k of Object.keys(r)) {
      if (on) delete next[k];
      else next[k] = r[k];
    }
    setRules((await setFaults(next)).rules);
  };

  const active = trip?.bookings.filter((b) => b.status === "confirmed") ?? [];
  const cancelled = trip?.bookings.filter((b) => b.status === "cancelled") ?? [];

  return (
    <div className="space-y-5">
      <section className="rounded-xl border border-stone-200 bg-white p-4">
        <div className="flex items-center justify-between">
          <h3 className="font-semibold">Bookings</h3>
          {trip && <span className="text-xs text-stone-500">{trip.trip_id} · plan v{trip.version}</span>}
        </div>
        {active.length === 0 ? (
          <p className="mt-2 text-sm text-stone-500">
            {turn.status === "cancelled" ? "This trip was cancelled." : "Nothing booked yet. Approve the plan to book it."}
          </p>
        ) : (
          <table className="mt-2 w-full text-sm">
            <tbody>
              {active.map((b) => (
                <tr key={b.pnr} className="border-b border-stone-100 align-top">
                  <td className="py-2 pr-2 text-stone-500">{LABEL[b.component]}</td>
                  <td className="py-2 pr-2">{b.description}</td>
                  <td className="py-2 pr-2 font-mono text-xs">{b.pnr}</td>
                  <td className="py-2 pr-2">
                    <span className={`rounded px-1.5 py-0.5 text-xs ${b.ticket_status?.startsWith("WL") ? "bg-orange-100 text-orange-800" : "bg-teal-100 text-teal-800"}`}>
                      {b.ticket_status ?? "CNF"}
                    </span>
                  </td>
                  <td className="py-2 text-right tabular-nums">{inr(b.amount)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {cancelled.length > 0 && (
          <div className="mt-3 text-xs text-stone-500">
            Cancelled: {cancelled.map((b) => `${LABEL[b.component]} ${b.pnr} (refunded ${inr(b.refunded)})`).join(" · ")}
          </div>
        )}
        {trip && trip.payments.length > 0 && (
          <div className="mt-3 space-y-0.5 text-xs text-stone-500">
            {trip.payments.map((p) => (
              <div key={p.id}>💳 {p.id}: {inr(p.amount)} {p.status.replace("_", " ")}{p.refunded ? `, ${inr(p.refunded)} refunded` : ""}</div>
            ))}
          </div>
        )}
      </section>

      {demo && (
        <section className="rounded-xl border border-dashed border-violet-300 bg-violet-50/50 p-4">
          <h3 className="font-semibold text-violet-900">Demo controls</h3>
          <p className="text-xs text-violet-800/70">
            Mock suppliers behind real interfaces. Inject a fault, then approve; or simulate a supplier event on a booked trip.
          </p>
          <div className="mt-3 text-xs font-medium uppercase tracking-wide text-violet-900/60">Next booking</div>
          <div className="mt-1 flex flex-wrap gap-2">
            {FAULTS.map((f) => {
              const on = Object.keys(f.rules).every((k) => rules[k] === f.rules[k]);
              return (
                <button key={f.label} title={f.hint} onClick={() => toggle(f.rules)}
                  className={`rounded-full border px-3 py-1 text-sm ${on ? "border-violet-700 bg-violet-700 text-white" : "border-violet-300 bg-white text-violet-900"}`}>
                  {on ? "✓ " : ""}{f.label}
                </button>
              );
            })}
          </div>
          <div className="mt-3 text-xs font-medium uppercase tracking-wide text-violet-900/60">Supplier events</div>
          <div className="mt-1 flex flex-wrap gap-2">
            {DISRUPTIONS.map((d) => (
              <button key={d.label} disabled={busy || turn.status !== "booked"}
                onClick={() => onDisrupt(d.kind, d.component, d.delay)}
                className="rounded-full border border-violet-300 bg-white px-3 py-1 text-sm text-violet-900 disabled:opacity-40">
                {d.label}
              </button>
            ))}
          </div>
          {turn.status !== "booked" && <p className="mt-1 text-xs text-violet-800/60">Supplier events need a booked trip.</p>}
        </section>
      )}

      {trip && trip.events.length > 0 && (
        <section>
          <h3 className="mb-2 text-sm font-semibold text-stone-500">Audit trail</h3>
          <ol className="space-y-1 border-l-2 border-stone-200 pl-3 font-mono text-xs">
            {trip.events.map((e, i) => (
              <li key={i} className={eventTone(e.type)}>
                <span className="text-stone-400">{new Date(e.at).toLocaleTimeString("en-GB")}</span>{" "}
                <span className="font-semibold">{e.type}</span>{" "}
                <span className="text-stone-500">
                  {Object.entries(e.detail).filter(([k]) => k !== "compensations").map(([k, v]) => `${k}=${String(v)}`).join(" ")}
                </span>
              </li>
            ))}
          </ol>
        </section>
      )}
    </div>
  );
}

function eventTone(type: string) {
  if (type.includes("failed") || type === "booking_unavailable") return "text-red-700";
  if (type.startsWith("compensation") || type === "refunded" || type === "cancelled") return "text-amber-700";
  if (type === "booking_completed" || type === "confirmed" || type === "rebooked") return "text-teal-700";
  return "text-stone-700";
}
