import { useState } from "react";
import type { Card, Journey, Leg, Option, Pending } from "../api";
import { day, duration, inr, MODE_ICON, time } from "../format";
import type { Step } from "../pacer";

/** Options of a pending question that are drawn as cards (the rest stay chat chips). */
export const hasCards = (p: Pending | null | undefined) =>
  !!p?.options.some((o) => o.card && o.card.kind !== "control");

interface Props {
  pending: Pending;
  busy: boolean;
  live: Step[];
  travellers: number;
  onChoose: (label: string, choice: number) => void;
}

/** The step the traveller is on: pick a plan mode, a travel mode, a class or a journey. */
export function ChoicePanel({ pending, busy, live, travellers, onChoose }: Props) {
  const opts = pending.options.map((o, i) => ({ o, n: i + 1 }));
  const cards = opts.filter(({ o }) => o.card && o.card.kind !== "control");
  const controls = opts.filter(({ o }) => o.card?.kind === "control");
  const kind = cards[0]?.o.card?.kind;
  const redates = cards.filter(({ o }) => o.card?.kind === "redate");
  const sorts = controls.filter(({ o }) => o.action?.startsWith("sort:"));
  const others = controls.filter(({ o }) => !o.action?.startsWith("sort:"));
  const running = live.find((s) => !s.done);
  const pick = (o: Option, n: number) => !busy && onChoose(o.label.replace(/ \(recommended\)$/, ""), n);

  return (
    <div className="relative">
      <div className="mb-4 flex flex-wrap items-end justify-between gap-3">
        <h2 className="text-lg font-semibold text-slate-900">{pending.text}</h2>
        {kind === "journey" && (
          <div className="flex overflow-hidden rounded-lg border border-slate-300 bg-white text-sm">
            <span className="bg-teal-700 px-3 py-1.5 font-medium text-white">{currentSort(sorts.map(({ o }) => o.action!))}</span>
            {sorts.map(({ o, n }) => (
              <button key={n} disabled={busy} onClick={() => pick(o, n)}
                className="border-l border-slate-300 px-3 py-1.5 text-slate-600 hover:bg-slate-50">{o.label}</button>
            ))}
          </div>
        )}
      </div>

      <div className={`${busy ? "pointer-events-none opacity-50" : ""} transition-opacity`}>
        {kind === "plan_mode" && (
          <>
            <p className="-mt-2 mb-4 text-sm text-slate-500">
              {(cards[0].o.card as Extract<Card, { kind: "plan_mode" }>).summary}
            </p>
            <div className="grid gap-4 md:grid-cols-2">
              {cards.map(({ o, n }) => <PlanModeCard key={n} o={o} onPick={() => pick(o, n)} />)}
            </div>
          </>
        )}
        {kind === "mode" && (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {cards.filter(({ o }) => o.card?.kind === "mode").map(({ o, n }) => {
              const card = o.card as ModeCardT;
              const dates = redates.filter(({ o: r }) => (r.card as RedateCardT).mode === card.mode);
              return <ModeCard key={n} card={card} onPick={() => pick(o, n)}
                dates={dates.map(({ o: r, n: rn }) => ({ card: r.card as RedateCardT, onPick: () => pick(r, rn) }))} />;
            })}
          </div>
        )}
        {kind === "redate" && (
          <div className="grid gap-3 sm:grid-cols-2">
            {redates.map(({ o, n }) => {
              const c = o.card as RedateCardT;
              return (
                <button key={n} onClick={() => pick(o, n)}
                  className="flex items-center justify-between rounded-xl border border-slate-200 bg-white p-4 text-left shadow-sm hover:border-teal-600">
                  <span>
                    <span className="block font-semibold text-slate-900">{c.label}</span>
                    <span className="text-xs text-slate-500">Journeys available</span>
                  </span>
                  <span className="text-right">
                    <span className="block text-[11px] uppercase tracking-wide text-slate-500">from</span>
                    <span className="font-bold tabular-nums">{inr(c.from_price)}</span>
                  </span>
                </button>
              );
            })}
          </div>
        )}
        {kind === "class" && (
          <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-3">
            {cards.map(({ o, n }) => <ClassCard key={n} card={o.card as ClassCardT} onPick={() => pick(o, n)} />)}
          </div>
        )}
        {kind === "journey" && (
          <div className="space-y-3">
            {cards.map(({ o, n }) => (
              <JourneyCard key={n} card={o.card as JourneyCardT} travellers={travellers} onPick={() => pick(o, n)} />
            ))}
          </div>
        )}
      </div>

      {others.length > 0 && (
        <div className="mt-4 flex flex-wrap gap-2">
          {others.map(({ o, n }) => (
            <button key={n} disabled={busy} onClick={() => pick(o, n)}
              className={o.action?.startsWith("more:")
                ? "rounded-lg border border-teal-700 bg-white px-4 py-2 text-sm font-medium text-teal-800 hover:bg-teal-50"
                : "rounded-lg px-3 py-2 text-sm text-slate-600 underline-offset-2 hover:text-teal-800 hover:underline"}>
              {o.label}
            </button>
          ))}
        </div>
      )}

      {busy && (
        <div className="absolute inset-x-0 top-12 mx-auto w-fit rounded-full bg-slate-900 px-4 py-2 text-sm text-white shadow-lg">
          <span className="mr-2 inline-block h-3 w-3 animate-spin rounded-full border-2 border-white border-t-transparent align-[-2px]" />
          {running ? `${running.label}…` : "Working…"}
        </div>
      )}
    </div>
  );
}

const currentSort = (others: string[]) => {
  const all = { best: "Recommended", cheapest: "Cheapest", fastest: "Fastest" };
  const left = Object.keys(all).find((k) => !others.some((a) => a.endsWith(`:${k}`)));
  return all[(left ?? "best") as keyof typeof all];
};

type ModeCardT = Extract<Card, { kind: "mode" }>;
type RedateCardT = Extract<Card, { kind: "redate" }>;
type ClassCardT = Extract<Card, { kind: "class" }>;
type JourneyCardT = Extract<Card, { kind: "journey" }>;

const SELECT = "rounded-lg bg-orange-500 px-5 py-2 text-sm font-semibold text-white shadow-sm hover:bg-orange-600";

function Badge({ children, tone = "teal" }: { children: React.ReactNode; tone?: string }) {
  const tones: Record<string, string> = {
    teal: "bg-teal-50 text-teal-800 ring-teal-200", green: "bg-emerald-50 text-emerald-800 ring-emerald-200",
    blue: "bg-sky-50 text-sky-800 ring-sky-200", amber: "bg-amber-50 text-amber-800 ring-amber-200",
    red: "bg-red-50 text-red-700 ring-red-200", slate: "bg-slate-100 text-slate-700 ring-slate-200",
  };
  return <span className={`rounded px-1.5 py-0.5 text-[11px] font-medium ring-1 ${tones[tone]}`}>{children}</span>;
}

function PlanModeCard({ o, onPick }: { o: Option; onPick: () => void }) {
  const card = o.card as Extract<Card, { kind: "plan_mode" }>;
  return (
    <button onClick={onPick}
      className={`group flex flex-col rounded-xl border-2 bg-white p-5 text-left shadow-sm transition hover:border-teal-600 hover:shadow-md ${card.recommended ? "border-teal-600" : "border-slate-200"}`}>
      <div className="flex items-center justify-between">
        <span className="text-3xl">{card.icon === "steps" ? "🧭" : "✨"}</span>
        {card.recommended && <Badge>Recommended</Badge>}
      </div>
      <span className="mt-3 text-base font-semibold text-slate-900">{o.label}</span>
      <span className="mt-1 flex-1 text-sm text-slate-600">{o.description}</span>
      <span className="mt-4 text-sm font-semibold text-teal-700 group-hover:underline">
        {card.icon === "steps" ? "Start choosing →" : "Plan it for me →"}
      </span>
    </button>
  );
}

function ModeCard({ card, onPick, dates }: {
  card: ModeCardT; onPick: () => void; dates: { card: RedateCardT; onPick: () => void }[];
}) {
  if (!card.available) {
    return (
      <div className="flex flex-col rounded-xl border border-dashed border-slate-300 bg-slate-50 p-5">
        <div className="flex items-center justify-between">
          <span className="text-3xl opacity-40 grayscale">{card.icon}</span>
          <Badge tone="slate">Not available</Badge>
        </div>
        <div className="mt-2 text-lg font-semibold text-slate-500">{card.name}</div>
        <div className="text-sm text-slate-500">{card.reason}</div>
        {dates.length > 0 ? (
          <div className="mt-4">
            <div className="text-[11px] uppercase tracking-wide text-slate-500">Available on</div>
            <div className="mt-1 flex flex-wrap gap-2">
              {dates.map(({ card: d, onPick: go }) => (
                <button key={d.date} onClick={go}
                  className="rounded-lg border border-teal-700 bg-white px-3 py-1.5 text-left text-sm text-teal-800 hover:bg-teal-50">
                  <span className="font-semibold">{d.label}</span>
                  <span className="ml-1 text-xs text-slate-500">from {inr(d.from_price)}</span>
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="mt-4 text-xs text-slate-400">No nearby dates either</div>
        )}
      </div>
    );
  }
  return (
    <div className={`flex flex-col rounded-xl border bg-white p-5 shadow-sm ${card.recommended ? "border-teal-600 ring-1 ring-teal-600" : "border-slate-200"}`}>
      <div className="flex items-center justify-between">
        <span className="text-3xl">{card.icon}</span>
        {card.recommended && <Badge>Best for you</Badge>}
      </div>
      <div className="mt-2 text-lg font-semibold">{card.name}</div>
      <div className="text-sm text-slate-500">{card.count} option{card.count === 1 ? "" : "s"} · fastest {duration(card.fastest_minutes ?? 0)}</div>
      <div className="mt-4 flex items-end justify-between">
        <div>
          <div className="text-[11px] uppercase tracking-wide text-slate-500">from</div>
          <div className="text-xl font-bold tabular-nums">{inr(card.from_price ?? 0)}</div>
        </div>
        <button onClick={onPick} className={SELECT}>Select</button>
      </div>
    </div>
  );
}

function ClassCard({ card, onPick }: { card: ClassCardT; onPick: () => void }) {
  return (
    <div className="flex flex-col rounded-xl border border-slate-200 bg-white p-4 shadow-sm">
      <div className="font-semibold text-slate-900">{card.name}</div>
      <p className="mt-0.5 text-sm text-slate-500">{card.about}</p>
      <div className="mt-2 flex flex-wrap gap-1">
        <Badge tone="slate">{card.count} option{card.count === 1 ? "" : "s"}</Badge>
        {card.mode === "train" && (
          <Badge tone={card.confirmed ? "green" : "amber"}>{card.confirmed ? `${card.confirmed} with confirmed seats` : "Waitlist / RAC only"}</Badge>
        )}
      </div>
      {card.policy && <p className="mt-2 text-xs text-slate-500">🛡️ {card.policy}</p>}
      <div className="mt-auto flex items-end justify-between pt-4">
        <div>
          <div className="text-[11px] uppercase tracking-wide text-slate-500">from</div>
          <div className="text-lg font-bold tabular-nums">{inr(card.from_price)}</div>
        </div>
        <button onClick={onPick} className={SELECT}>Select</button>
      </div>
    </div>
  );
}

function availabilityTone(a: string): string {
  if (a.startsWith("AVL")) return "green";
  if (a.startsWith("RAC") || a.includes("seats left")) return "amber";
  if (a.startsWith("WL")) return "red";
  return "slate";
}

const TAG_TONE: Record<string, string> = { Recommended: "teal", Cheapest: "green", Fastest: "blue" };

function JourneyCard({ card, travellers, onPick }: { card: JourneyCardT; travellers: number; onPick: () => void }) {
  const [open, setOpen] = useState(false);
  const j: Journey = card.journey;
  const main = j.legs.filter((l) => l.mode !== "cab");
  const first = main[0] ?? j.legs[0];
  const last = main[main.length - 1] ?? j.legs[j.legs.length - 1];
  const cabs = j.legs.filter((l) => l.mode === "cab");
  const stops = main.length - 1;
  const availability = main.map((l) => l.availability).find(Boolean);
  const nextDay = day(last.arrival) !== day(first.departure);

  return (
    <div className="rounded-xl border border-slate-200 bg-white shadow-sm transition hover:shadow-md">
      <div className="flex flex-wrap items-center gap-x-6 gap-y-3 p-4">
        <div className="w-44 min-w-0">
          <div className="flex items-center gap-2">
            <span className="text-xl">{MODE_ICON[j.main_mode]}</span>
            <div className="min-w-0">
              <div className="truncate text-sm font-semibold text-slate-900" title={main.map((l) => l.carrier).join(" + ")}>
                {main.map((l) => l.carrier).join(" + ")}
              </div>
              <div className="text-xs text-slate-500">{card.class_name}</div>
            </div>
          </div>
        </div>

        <div className="flex flex-1 items-center gap-3">
          <div className="text-right">
            <div className="text-lg font-bold tabular-nums">{time(first.departure)}</div>
            <div className="max-w-28 truncate text-xs text-slate-500" title={first.origin}>{first.origin}</div>
          </div>
          <div className="flex-1 text-center">
            <div className="text-xs text-slate-500">{duration(j.door_to_door_minutes)} door to door</div>
            <div className="relative my-1 h-px bg-slate-300">
              <span className="absolute -top-1 left-0 h-2 w-2 rounded-full bg-slate-400" />
              <span className="absolute -top-1 right-0 h-2 w-2 rounded-full bg-slate-400" />
            </div>
            <div className="text-[11px] text-slate-500">
              {stops > 0 ? `${stops} change${stops > 1 ? "s" : ""}` : "Direct"}
              {cabs.length > 0 && ` · ${cabs.length} cab transfer${cabs.length > 1 ? "s" : ""}`}
            </div>
          </div>
          <div>
            <div className="text-lg font-bold tabular-nums">
              {time(last.arrival)}{nextDay && <sup className="ml-0.5 text-[10px] font-medium text-orange-600">+1</sup>}
            </div>
            <div className="max-w-28 truncate text-xs text-slate-500" title={last.destination}>{last.destination}</div>
          </div>
        </div>

        <div className="ml-auto flex items-center gap-4">
          <div className="text-right">
            <div className="text-xl font-bold tabular-nums">{inr(j.total_cost)}</div>
            <div className="text-[11px] text-slate-500">
              {travellers > 1 ? `for ${travellers} travellers` : "per traveller"}
              {card.budget_pct !== null && ` · ${card.budget_pct}% of budget`}
            </div>
          </div>
          <button onClick={onPick} className={SELECT}>Select</button>
        </div>
      </div>

      <div className="flex flex-wrap items-center gap-1.5 border-t border-slate-100 px-4 py-2">
        {card.tags.map((t) => <Badge key={t} tone={TAG_TONE[t]}>{t}</Badge>)}
        {availability && <Badge tone={availabilityTone(availability)}>{availability}</Badge>}
        {j.risk_flags.filter((f) => !(availability && /^(rac|waitlist)/i.test(f)))
          .map((f) => <Badge key={f} tone="amber">{f.replace(/_/g, " ")}</Badge>)}
        {card.policy && <span className="ml-1 truncate text-xs text-slate-500">🛡️ {card.policy}</span>}
        <button onClick={() => setOpen(!open)} className="ml-auto text-xs font-medium text-teal-700 hover:underline">
          {open ? "Hide details" : "Journey details"}
        </button>
      </div>

      {open && (
        <ol className="space-y-1.5 border-t border-slate-100 bg-slate-50 px-4 py-3 text-xs text-slate-600">
          {j.legs.map((l, i) => <LegRow key={i} l={l} />)}
        </ol>
      )}
    </div>
  );
}

function LegRow({ l }: { l: Leg }) {
  return (
    <li className="flex flex-wrap gap-x-2">
      <span>{MODE_ICON[l.mode]}</span>
      <span className="font-medium text-slate-800">{time(l.departure)}–{time(l.arrival)}</span>
      <span>{l.origin} → {l.destination}</span>
      <span className="text-slate-400">· {l.carrier} · {duration(l.duration_minutes)}</span>
      {l.mode === "cab" && <span className="text-slate-400">· ~{inr(l.cost)}, paid locally</span>}
    </li>
  );
}
