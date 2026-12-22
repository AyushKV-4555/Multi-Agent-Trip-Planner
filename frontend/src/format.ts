// Formatting helpers. All times are shown in IST, whatever the viewer's own time zone.

const TZ = "Asia/Kolkata";

export const inr = (n: number) => `₹${Math.round(n).toLocaleString("en-IN")}`;

export const time = (iso: string) =>
  new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", timeZone: TZ });

export const day = (iso: string) =>
  new Date(iso.length === 10 ? `${iso}T12:00:00+05:30` : iso)
    .toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", timeZone: TZ });

export const duration = (minutes: number) => {
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m`;
};

export const MODE_ICON: Record<string, string> = { flight: "✈️", train: "🚆", bus: "🚌", cab: "🚕" };

export const WEATHER_ICON: Record<string, string> = {
  clear: "☀️", partly_cloudy: "⛅", cloudy: "☁️", fog: "🌫️", drizzle: "🌦️", rain: "🌧️",
  heavy_rain: "🌧️", thunderstorm: "⛈️", snow: "❄️",
};

// One colour per day, used on the timeline and the map. Distinct and colour-blind friendly-ish.
export const DAY_COLOURS = ["#0f766e", "#c2410c", "#7c3aed", "#0369a1", "#be123c", "#4d7c0f", "#a16207"];
export const dayColour = (n: number) => DAY_COLOURS[(n - 1) % DAY_COLOURS.length];
