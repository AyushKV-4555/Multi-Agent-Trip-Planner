import type { Itinerary, Weather } from "../api";
import { day } from "../format";

const icon = (summary: string) =>
  /thunder/i.test(summary) ? "⛈️" : /snow/i.test(summary) ? "❄️" : /rain|shower|drizzle/i.test(summary) ? "🌧️"
    : /fog/i.test(summary) ? "🌫️" : /cloud/i.test(summary) ? "⛅" : "☀️";

export function WeatherPanel({ w }: { w: Weather }) {
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <h3 className="font-semibold text-slate-900">Weather</h3>
      {!w.available ? (
        <p className="mt-1 text-sm text-slate-500">{w.note || "Weather unavailable for these dates."}</p>
      ) : (
        <>
          <div className="mt-2 flex gap-2 overflow-x-auto pb-1">
            {w.days.map((d) => (
              <div key={d.date} className="min-w-24 rounded-lg bg-slate-50 px-3 py-2 text-center text-xs">
                <div className="font-medium text-slate-700">{day(d.date)}</div>
                <div className="text-xl">{icon(d.summary)}</div>
                <div className="tabular-nums text-slate-800">{Math.round(d.temp_min_c)}–{Math.round(d.temp_max_c)}°C</div>
                <div className="text-slate-500">{d.summary}</div>
                {d.rain_chance >= 0.3 && <div className="text-sky-700">{Math.round(d.rain_chance * 100)}% rain</div>}
              </div>
            ))}
          </div>
          {w.warnings.map((x) => <p key={x} className="mt-2 text-sm text-amber-800">⚠️ {x}</p>)}
          {w.note && <p className="mt-1 text-xs text-slate-500">{w.note}</p>}
        </>
      )}
    </div>
  );
}

export function ItineraryView({ it, weather }: { it: Itinerary; weather: Weather | null }) {
  const forDay = (date: string) => weather?.days.find((d) => d.date === date);
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <h3 className="font-semibold text-slate-900">Day-by-day plan</h3>
      <ol className="mt-3 space-y-4">
        {it.days.map((d) => {
          const w = forDay(d.date);
          return (
            <li key={d.day} className="border-l-2 border-teal-600 pl-4">
              <div className="flex flex-wrap items-baseline gap-2">
                <span className="font-semibold text-slate-900">Day {d.day}: {d.title}</span>
                <span className="text-xs text-slate-500">{day(d.date)}</span>
                {w && <span className="text-xs text-slate-500">{icon(w.summary)} {Math.round(w.temp_max_c)}°C</span>}
              </div>
              <ul className="mt-1.5 space-y-1 text-sm">
                {d.activities.map((a, i) => (
                  <li key={i} className="flex gap-3">
                    <span className="w-12 shrink-0 tabular-nums text-slate-500">{a.time}</span>
                    <span><b className="font-medium text-slate-800">{a.title}</b>
                      {a.details && <span className="text-slate-600">: {a.details}</span>}</span>
                  </li>
                ))}
              </ul>
              {d.meals.length > 0 && <p className="mt-1.5 text-xs text-slate-600">🍽️ {d.meals.join(" · ")}</p>}
              {d.tip && <p className="mt-0.5 text-xs text-teal-800">💡 {d.tip}</p>}
            </li>
          );
        })}
      </ol>
    </div>
  );
}

export function TipsPanel({ tips, sources }: { tips: string[]; sources: { section: string; source: string }[] }) {
  const links = [...new Set(sources.map((s) => s.source))];
  if (!tips.length && !links.length) return null;
  return (
    <div className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <h3 className="font-semibold text-slate-900">Travel tips</h3>
      <ul className="mt-1 list-disc space-y-0.5 pl-5 text-sm text-slate-700">
        {tips.map((t) => <li key={t}>{t}</li>)}
      </ul>
      {links.length > 0 && (
        <p className="mt-2 text-xs text-slate-500">
          Local knowledge from: {links.map((l, i) => (
            <span key={l}>{i > 0 && ", "}{l.startsWith("http") ? <a className="underline" href={l} target="_blank" rel="noreferrer">Wikivoyage</a> : l}</span>
          ))}
        </p>
      )}
    </div>
  );
}
