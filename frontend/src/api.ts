// Types mirror the backend's snapshot (app/api/__init__.py) and schemas (app/schemas/__init__.py).

export type Mode = "flight" | "train" | "bus";

export interface Transport {
  id: string; mode: Mode; direction: "outbound" | "return"; operator: string; number: string;
  travel_class: string; from_city: string; to_city: string; from_point: string; to_point: string;
  depart: string; arrive: string; duration_min: number; price: number; transfer_note: string | null;
}

export interface Hotel {
  id: string; name: string; city: string; area: string; rating: number; stars: number;
  tier: "budget" | "mid" | "luxury"; price_per_night: number; max_guests: number; rooms: number;
  amenities: string[]; tags: string[];
}

export interface Budget {
  transport: number; hotel: number; local_transport: number; food: number; total: number;
  budget: number | null; nights: number; over_by: number;
}

export interface WeatherDay {
  date: string; summary: string; temp_max_c: number; temp_min_c: number; rain_chance: number;
  source: "forecast" | "climate";
}
export interface Weather { available: boolean; days: WeatherDay[]; warnings: string[]; note: string }

export interface DayPlan {
  day: number; date: string; title: string; meals: string[]; tip: string;
  activities: { time: string; title: string; details: string }[];
}
export interface Itinerary { days: DayPlan[]; tips: string[] }

export interface ModeCard {
  mode: Mode; available: boolean; reason: string | null; count: number;
  from_price: number | null; fastest_min: number | null;
}

export interface Suggestion {
  outbound: Transport; inbound: Transport; hotel: Hotel; budget: Budget; changes: string[]; saving: number;
}

export type Pending =
  | { kind: "details"; message: string }
  | { kind: "mode"; message: string; cards: ModeCard[]; preferred: Mode | null }
  | { kind: "transport"; message: string; direction: "outbound" | "return"; options: Transport[] }
  | { kind: "hotel"; message: string; options: Hotel[]; nights: number }
  | { kind: "budget"; message: string; budget: Budget; suggestion: Suggestion | null; lowest: number }
  | { kind: "review"; message: string; warnings: string[] };

export interface Details {
  origin: string | null; destination: string | null; origin_name: string | null; destination_name: string | null;
  start_date: string | null; end_date: string | null; travellers: number | null; budget: number | null;
  mode: Mode | null; interests: string[]; preferences: string[];
}

export interface Booking {
  id: string; status: string; total: number; created_at: string | null; origin: string; destination: string;
  origin_name: string; destination_name: string;
  start_date: string; end_date: string; travellers: number; conversation_id: string | null;
  plan: { outbound: Transport; inbound: Transport; hotel: Hotel; budget: Budget; itinerary: Itinerary; weather: Weather };
}

export interface Message { role: "user" | "assistant"; content: string }

export type Stage = "details" | "transport" | "hotel" | "budget" | "itinerary" | "review" | "booked";

export interface TripState {
  thread_id: string; user_id: string; stage: Stage; pending: Pending | null; messages: Message[];
  details: Details; outbound: Transport | null; inbound: Transport | null; hotel: Hotel | null;
  budget: Budget | null; weather: Weather | null; itinerary: Itinerary | null;
  knowledge: { section: string; source: string }[]; issues: { code: string; message: string }[];
  booking: Booking | null;
}

export interface City { id: string; name: string; state: string }

export interface TripForm {
  origin: string; destination: string; start_date: string; end_date: string; travellers: number;
  budget?: number; mode?: Mode; interests: string[];
}

export type ChatInput = { text: string } | { choice: Record<string, unknown> } | { form: TripForm };

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new ApiError(res.status, body.detail ?? `Request failed (${res.status})`);
  }
  return res.json();
}

/** A stable anonymous id for this browser (no login). */
export function userId(): string {
  let id = localStorage.getItem("tp.user");
  if (!id) {
    id = `u-${crypto.randomUUID().slice(0, 12)}`;
    localStorage.setItem("tp.user", id);
  }
  return id;
}

/** Send one input and read the SSE stream (EventSource can't POST, so fetch + a reader). */
export async function sendChat(input: ChatInput, threadId: string | null,
                               onThread: (id: string) => void, onProgress: (label: string) => void): Promise<TripState> {
  const res = await fetch("/api/chat", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_id: userId(), thread_id: threadId, ...input }),
  });
  if (!res.ok || !res.body) await json(res);
  const reader = res.body!.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  let state: TripState | null = null;
  let error: string | null = null;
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
      if (event === "thread") onThread(payload.thread_id);
      else if (event === "progress") onProgress(payload.label);
      else if (event === "state") state = payload;
      else if (event === "error") error = payload.message;
    }
  }
  if (error && !state) throw new ApiError(500, error);
  if (!state) throw new ApiError(500, "The connection closed before the planner finished.");
  return state;
}

export const getConversation = (id: string) =>
  fetch(`/api/conversations/${id}?user_id=${userId()}`).then(json<TripState>);
export const getBookings = () => fetch(`/api/bookings?user_id=${userId()}`).then(json<Booking[]>);
export const cancelBooking = (id: string) =>
  fetch(`/api/bookings/${id}?user_id=${userId()}`, { method: "DELETE" }).then(json<{ cancelled: string }>);
export const getCities = () => fetch("/api/cities").then(json<City[]>);
export const getPreferences = () =>
  fetch(`/api/users/${userId()}/preferences`).then(json<{ home_city: string | null; home_city_name: string | null;
    preferred_mode: Mode | null; interests: string[] }>);
