import type { Progress } from "./api";

/** A step as shown in the chat: running (spinner) or done (tick). */
export interface Step { node: string; label: string; events: string[]; done: boolean }

/**
 * Plays streamed progress at a human pace.
 *
 * The planner's searches run against local data, so a whole plan can finish in a few hundred
 * milliseconds and the steps would flash past unread. Each step stays on screen as "running"
 * for at least its dwell time before it is ticked off. Parallel searches start together and
 * finish one after another. Only the display is paced: the server works at full speed, and
 * when a step really takes longer (the language model), it is shown for as long as it runs.
 */
const DWELL: Record<string, number> = {
  load_profile: 350, intake: 900, advise: 1200, prepare: 300,
  outbound: 1200, return: 1200, stay: 1200, weather: 900, guide: 1000,
  optimize: 800, itinerary: 800, validate: 600, replan: 900, present: 700,
  finalize: 600, book: 1500, cancel: 900, action: 600, disrupt: 1000, respond: 400,
  choose: 1300,
};
const DEFAULT_DWELL = 500;
// Steps that aren't work the traveller would recognise (the approval wait pauses the run).
const HIDDEN = new Set(["await_approval"]);

/** A short human detail for a finished step, from its audit events; null to show none. */
export function stepDetail(node: string, events: string[]): string | null {
  const e = events[0] ?? "";
  const rest = e.includes(": ") ? e.slice(e.indexOf(": ") + 2) : e;
  switch (node) {
    case "choose":
      return events.filter((x) => /^(outbound|return): /.test(x))
        .map((x) => x.replace(/^(outbound|return): /, (_, d) => d === "outbound" ? "there: " : "back: "))
        .join(", ") || null;                                  // "there: 73 options, back: 70 options"
    case "outbound": case "return": case "stay": case "guide":
      return rest || null;                                   // "14 options", "32 hotels", "4 tips"
    case "weather": return rest ? `${rest} forecast` : null;
    case "optimize":
      return rest.startsWith("infeasible") ? "nothing fits yet" : `best total ${rest}`;
    case "itinerary": return rest.replace("items", "stops") || null;
    case "validate": return rest === "ok" ? "all checks passed" : "found something to fix";
    case "replan": return "trying another option";
    case "advise": return rest.replace("sources", "guide sources") || null;
    default: return null;
  }
}
const GAP = 180;              // between two ticks, so parallel steps finish one by one
const MAX_ADDED = 9000;       // most delay added per turn (replan loops stay bounded)

export class StepPlayer {
  private queue: Progress[] = [];
  private steps: Step[] = [];
  private startedAt = new Map<string, number>();
  private lastTick = 0;
  private added = 0;
  private timer: ReturnType<typeof setTimeout> | undefined;
  private waiters: (() => void)[] = [];
  private stopped = false;

  constructor(private onChange: (steps: Step[]) => void) {}

  push(p: Progress) {
    if (this.stopped || HIDDEN.has(p.node)) return;
    this.queue.push(p);
    this.pump();
  }

  /** Resolves once every received step has been shown. */
  drained(): Promise<void> {
    if (!this.queue.length && this.timer === undefined) return Promise.resolve();
    return new Promise((resolve) => this.waiters.push(resolve));
  }

  /** Stop pacing (e.g. the request failed): show nothing more, release waiters. */
  stop() {
    this.stopped = true;
    if (this.timer !== undefined) clearTimeout(this.timer);
    this.timer = undefined;
    this.queue = [];
    this.release();
  }

  private pump() {
    if (this.timer !== undefined) return;
    while (this.queue.length) {
      const p = this.queue[0];
      const now = performance.now();
      if ((p.state ?? "done") === "done" && this.added < MAX_ADDED) {
        const shown = this.startedAt.get(p.node) ?? now;
        const due = Math.max(shown + (DWELL[p.node] ?? DEFAULT_DWELL), this.lastTick + GAP);
        if (due > now) {
          const wait = Math.min(due - now, MAX_ADDED - this.added);
          this.added += wait;
          this.timer = setTimeout(() => { this.timer = undefined; this.pump(); }, wait);
          return;
        }
      }
      this.queue.shift();
      this.apply(p, performance.now());
    }
    this.release();
  }

  private apply(p: Progress, now: number) {
    if (p.state === "started") {
      this.startedAt.set(p.node, now);
      this.steps = [...this.steps, { node: p.node, label: p.label, events: [], done: false }];
    } else {
      this.lastTick = now;
      const i = this.steps.map((s) => s.node === p.node && !s.done).lastIndexOf(true);
      const step = { node: p.node, label: p.label, events: p.events, done: true };
      this.steps = i >= 0 ? this.steps.map((s, j) => (j === i ? step : s)) : [...this.steps, step];
    }
    this.onChange(this.steps);
  }

  private release() {
    const w = this.waiters;
    this.waiters = [];
    w.forEach((resolve) => resolve());
  }
}
