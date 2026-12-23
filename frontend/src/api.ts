// Typed client for the planner API. Types mirror the backend's Pydantic models (fields the UI uses).

export type Mode = "flight" | "train" | "bus" | "cab";

export interface Leg {
  mode: Mode;
  origin: string;
  destination: string;
  departure: string;
  arrival: string;
  cost: number;
  carrier: string;
  booking_class: string | null;
  status: string | null;
  availability: string | null;
  confirm_probability: number;
  duration_minutes: number;
}

export interface BookingRef { kind: "flight" | "train" | "bus"; option: string; price: number }

export interface Journey {
  id: string;
  direction: "outbound" | "return";
  legs: Leg[];
  total_cost: number;
  main_mode: Mode;
  risk_flags: string[];
  score: number;
  summary: string;
  booking_ref: BookingRef | null;
  departure: string;
  arrival: string;
  door_to_door_minutes: number;
}

export interface Stay {
  hotel: { name: string; stars: number; rating: number; review_count: number; area_name: string; amenities: string[] };
  room: { room_name: string; refundable: boolean; breakfast_included: boolean };
  rooms: number;
  check_in: string;
  check_out: string;
  total_cost: number;
}

export interface Activity {
  kind: "attraction" | "meal" | "transfer";
  name: string;
  start: string;
  end: string;
  category: string | null;
  fee_total: number;
  note: string | null;
  travel_minutes_before: number;
}

export interface Weather {
  temp_max_c: number;
  temp_min_c: number;
  rain_probability: number;
  condition: string;
  source: "forecast" | "climate_normal";
}

export interface DayPlan {
  date: string;
  kind: "arrival" | "full" | "departure" | "arrival_and_departure";
  activities: Activity[];
  weather: Weather | null;
  notes: string[];
}

export interface Costs {
  outbound: number;
  return_: number;
  stay: number;
  activities: number;
  daily_expenses: number;
  budget: number | null;
  total: number;
  remaining: number | null;
}

export interface Issue {
  code: string;
  severity: "error" | "warning" | "info";
  message: string;
}

export interface TripRequest {
  start_date: string | null;
  end_date: string | null;
  travellers: { adults: number; children: number; seniors: number };
  budget_total: number | null;
  preferences: { style: string; pace: string; diet: string };
  one_way: boolean;
}

export const travellerCount = (r: TripRequest | null | undefined) =>
  r ? r.travellers.adults + r.travellers.children + r.travellers.seniors : 0;

export interface TripPlan {
  version: number;
  request: TripRequest;
  outbound: Journey | null;
  return_journey: Journey | null;
  stay: Stay | null;
  days: DayPlan[];
  costs: Costs;
  issues: Issue[];
  tips: { text: string; source: { n: number; label: string; url: string } }[];
  notes: string[];
  assumptions: string[];
}

/** How an option is drawn as a card (absent: a plain chat chip). */
export type Card =
  | { kind: "plan_mode"; icon: "steps" | "magic"; summary: string; recommended?: boolean }
  | { kind: "mode"; mode: Mode; icon: string; name: string; from_price?: number; fastest_minutes?: number;
      count: number; recommended?: boolean; available: boolean; reason?: string }
  | { kind: "redate"; mode: Mode | null; date: string; from_price: number; label: string }
  | { kind: "class"; mode: Mode; class: string; name: string; about: string; from_price: number;
      count: number; confirmed: number; policy: string }
  | { kind: "journey"; journey: Journey; tags: string[]; budget_pct: number | null;
      class_name: string | null; policy: string | null }
  | { kind: "control" };

export interface Option {
  label: string;
  description: string;
  action: string | null;
  card?: Card | null;
}

export interface Pending {
  kind: "missing_info" | "choice";
  text: string;
  options: Option[];
}

export interface Booking {
  component: "outbound" | "return" | "stay";
  kind: string;
  description: string;
  amount: number;
  pnr: string | null;
  ticket_status: string | null;
}

export interface Point { name: string; lat: number; lon: number }
export interface Stop extends Point { day: number; date: string; order: number; start: string; category: string | null }
export interface MapData {
  origin: Point;
  destination: Point;
  hotel: (Point & { stars: number; area: string }) | null;
  stops: Stop[];
}

export interface Turn {
  thread_id: string;
  reply: string;
  brief: string | null;
  changes: string[];
  plan: TripPlan | null;
  pending: Pending | null;
  trip_id: string | null;
  status: "draft" | "approved" | "booked" | "cancelled";
  awaiting_approval: boolean;
  bookings: Booking[];
  events: string[];
  map: MapData | null;
  usage: Partial<Usage>;  // empty for turns restored from history
  notices: string[];
  stage: Stage;
  selected: Partial<Record<"outbound" | "return", Journey>>;
  request: TripRequest | null;
  route: string | null;
}

export type Stage = "details" | "plan_mode" | "outbound" | "return" | "review" | "booked";
export interface City { id: string; name: string; state: string }

/** Language-model work behind one turn (live_calls = calls that reached the model). */
export interface Usage { calls: number; live_calls: number; tokens: number; llm_ms: number; failed: number }

/** A graph step starting or finishing; parallel searches start together. */
export interface Progress { node: string; label: string; state?: "started" | "done"; events: string[] }

export interface TripStatus {
  trip_id: string;
  status: string;
  version: number;
  bookings: { component: string; description: string; pnr: string | null; ticket_status: string | null;
              amount: number; status: string; refunded: number }[];
  payments: { id: string; amount: number; refunded: number; status: string }[];
  events: { at: string; type: string; detail: Record<string, unknown> }[];
}

export class ApiError extends Error {
  constructor(public status: number, message: string) {
    super(message);
  }
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch { /* not JSON */ }
    throw new ApiError(res.status, detail);
  }
  return res.json() as Promise<T>;
}

export interface ChatHandlers {
  onThread?: (threadId: string) => void;
  onProgress?: (p: Progress) => void;
}

/** POST a message and read the SSE stream (EventSource can't POST, so fetch + a reader). */
export async function sendMessage(message: string, threadId: string | null, userId: string | null,
                                  handlers: ChatHandlers = {}, choice?: number): Promise<Turn> {
  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ message, thread_id: threadId, user_id: userId, choice: choice ?? null }),
  });
  if (!res.ok || !res.body) await json(res);

  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let result: Turn | null = null;
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += value;
    let cut;
    while ((cut = buffer.indexOf("\n\n")) >= 0) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      const event = /^event: (.*)$/m.exec(block)?.[1];
      const data = /^data: (.*)$/m.exec(block)?.[1];
      if (!event || !data) continue;
      const payload = JSON.parse(data);
      if (event === "thread") handlers.onThread?.(payload.thread_id);
      else if (event === "progress") handlers.onProgress?.(payload);
      else if (event === "result") result = payload;
      else if (event === "error") throw new ApiError(500, payload.message);
    }
  }
  if (!result) throw new ApiError(500, "The connection closed before the planner finished.");
  return result;
}

export const getThread = (id: string) => fetch(`/api/threads/${id}`).then(json<Turn>);
export const getTrip = (id: string) => fetch(`/api/threads/${id}/trip`).then(json<TripStatus>);
export const getCities = () => fetch("/api/cities").then(json<City[]>);
export const getHealth = () => fetch("/api/health").then(json<{ status: string; demo_mode: boolean }>);

export const disrupt = (id: string, kind: string, component: string, delay_minutes = 0) =>
  fetch(`/api/threads/${id}/disruptions`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ kind, component, delay_minutes }),
  }).then(json<Turn>);

export const getFaults = () => fetch("/api/demo/faults").then(json<{ rules: Record<string, string> }>);
export const setFaults = (rules: Record<string, string>) =>
  fetch("/api/demo/faults", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ rules }),
  }).then(json<{ rules: Record<string, string> }>);
