import type { Journey, TripPlan } from "../api";
import { MODE_ICON, WEATHER_ICON, day, dayColour, duration, inr, time } from "../format";

export function Itinerary({ plan, changes }: { plan: TripPlan; changes: string[] }) {
  const warnings = plan.issues.filter((i) => i.severity !== "info");
  return (
    <div className="space-y-5">
      {changes.length > 0 && (
        <section className="rounded-xl border border-amber-300 bg-amber-50 p-3 text-sm">
          <h3 className="font-semibold text-amber-900">What changed in v{plan.version}</h3>
          <ul className="mt-1 list-disc pl-5 text-amber-900">{changes.map((c) => <li key={c}>{c}</li>)}</ul>
        </section>
      )}
      {warnings.length > 0 && (
        <section className="space-y-1">
          {warnings.map((w) => (
            <div key={w.code + w.message}
              className={`rounded-lg px-3 py-2 text-sm ${w.severity === "error" ? "bg-red-50 text-red-800" : "bg-orange-50 text-orange-900"}`}>
              ⚠️ {w.message}
            </div>
          ))}
        </section>
      )}

      <div className="grid gap-3 sm:grid-cols-2">
        {plan.outbound && <JourneyCard title="Getting there" j={plan.outbound} />}
        {plan.return_journey && <JourneyCard title="Coming back" j={plan.return_journey} />}
      </div>

      {plan.stay && (
        <section className="rounded-xl border border-stone-200 bg-white p-4">
          <div className="flex items-start justify-between gap-3">
            <div>
              <div className="text-xs font-medium uppercase tracking-wide text-stone-400">Stay</div>
              <div className="mt-0.5 font-semibold">🏨 {plan.stay.hotel.name}</div>
              <div className="text-sm text-stone-500">
                {"★".repeat(plan.stay.hotel.stars)} · {plan.stay.hotel.rating}/5 ({plan.stay.hotel.review_count} reviews) · {plan.stay.hotel.area_name}
              </div>
              <div className="mt-1 text-sm text-stone-600">
                {plan.stay.rooms} × {plan.stay.room.room_name}, {day(plan.stay.check_in)} → {day(plan.stay.check_out)}
                {plan.stay.room.breakfast_included && " · breakfast"}
                {plan.stay.room.refundable ? " · free cancellation" : " · non-refundable"}
              </div>
            </div>
            <div className="text-right font-semibold">{inr(plan.stay.total_cost)}</div>
          </div>
        </section>
      )}

      <section>
        <h3 className="mb-2 text-sm font-semibold text-stone-500">Day by day</h3>
        <ol className="space-y-3">
          {plan.days.map((d, i) => (
            <li key={d.date} className="rounded-xl border border-stone-200 bg-white p-4">
              <div className="flex items-center justify-between">
                <div className="flex items-center gap-2 font-semibold">
                  <span className="inline-flex h-6 w-6 items-center justify-center rounded-full text-xs text-white"
                    style={{ background: dayColour(i + 1) }}>{i + 1}</span>
                  {day(d.date)}
                </div>
                {d.weather && (
                  <span className="text-sm text-stone-500"
                    title={d.weather.source === "forecast" ? "Forecast" : "Typical for the month"}>
                    {WEATHER_ICON[d.weather.condition] ?? ""} {Math.round(d.weather.temp_min_c)}–{Math.round(d.weather.temp_max_c)}°C
                    {d.weather.rain_probability >= 0.4 && ` · ${Math.round(d.weather.rain_probability * 100)}% rain`}
                    {d.weather.source !== "forecast" && " (typical)"}
                  </span>
                )}
              </div>
              {d.activities.length === 0 && d.notes.length === 0 && (
                <p className="mt-2 text-sm text-stone-400">Free time.</p>
              )}
              <ul className="mt-2 space-y-1.5 border-l-2 pl-3" style={{ borderColor: dayColour(i + 1) }}>
                {d.activities.map((a) => (
                  <li key={a.start + a.name} className="text-sm">
                    <span className="font-mono text-xs text-stone-400">{time(a.start)}</span>{" "}
                    {a.kind === "meal" ? <span className="text-stone-500">🍽 {a.name}</span> : (
                      <>
                        <span className="font-medium">{a.name}</span>
                        <span className="text-stone-400"> · {duration(minutesBetween(a.start, a.end))}</span>
                        {a.fee_total > 0 && <span className="text-stone-400"> · {inr(a.fee_total)}</span>}
                      </>
                    )}
                    {a.note && <div className="text-xs text-stone-500">{a.note}</div>}
                  </li>
                ))}
                {d.notes.map((n) => <li key={n} className="text-sm italic text-stone-500">{n}</li>)}
              </ul>
            </li>
          ))}
        </ol>
      </section>

      {plan.tips.length > 0 && (
        <section className="rounded-xl border border-teal-200 bg-teal-50/60 p-4">
          <h3 className="text-sm font-semibold text-teal-900">Local tips</h3>
          <ul className="mt-2 space-y-1.5 text-sm">
            {plan.tips.map((t) => (
              <li key={t.text}>
                {t.text}{" "}
                <a href={t.source.url} target="_blank" rel="noreferrer" className="text-xs text-teal-700 underline">
                  {t.source.label}
                </a>
              </li>
            ))}
          </ul>
          <p className="mt-2 text-xs text-stone-500">Travel guide text: Wikivoyage contributors, CC BY-SA 4.0.</p>
        </section>
      )}

      {(plan.notes.length > 0 || plan.assumptions.length > 0) && (
        <details className="text-xs text-stone-500">
          <summary className="cursor-pointer">Assumptions and search notes</summary>
          <ul className="mt-1 list-disc pl-5">{[...plan.assumptions, ...plan.notes].map((n) => <li key={n}>{n}</li>)}</ul>
        </details>
      )}
    </div>
  );
}

function JourneyCard({ title, j }: { title: string; j: Journey }) {
  return (
    <section className="rounded-xl border border-stone-200 bg-white p-4">
      <div className="flex items-start justify-between">
        <div className="text-xs font-medium uppercase tracking-wide text-stone-400">{title}</div>
        <div className="font-semibold">{inr(j.total_cost)}</div>
      </div>
      <div className="mt-1 font-semibold">
        {day(j.departure)} · {time(j.departure)} → {time(j.arrival)}
        <span className="ml-1 text-sm font-normal text-stone-500">({duration(j.door_to_door_minutes)})</span>
      </div>
      <ul className="mt-2 space-y-1 text-sm">
        {j.legs.map((l) => (
          <li key={l.departure + l.carrier} className={l.mode === "cab" ? "text-stone-400" : ""}>
            {MODE_ICON[l.mode]} {l.mode === "cab" ? `Taxi to ${l.destination}` : l.carrier}
            <span className="text-stone-400"> · {time(l.departure)}–{time(l.arrival)}</span>
            {l.status && l.status !== "available" && (
              <span className="ml-1 rounded bg-orange-100 px-1 text-xs text-orange-800">{l.status}</span>
            )}
          </li>
        ))}
      </ul>
      {j.risk_flags.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-1">
          {j.risk_flags.map((f) => (
            <span key={f} className="rounded bg-stone-100 px-1.5 py-0.5 text-xs text-stone-600">{f.replace(/_/g, " ")}</span>
          ))}
        </div>
      )}
    </section>
  );
}

const minutesBetween = (a: string, b: string) => Math.round((Date.parse(b) - Date.parse(a)) / 60000);
