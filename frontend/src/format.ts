// Formatting helpers. Times are shown as the backend sends them (IST wall-clock times).

export const inr = (n: number) => `₹${Math.round(n).toLocaleString("en-IN")}`;

export const time = (iso: string) => iso.slice(11, 16);

export const day = (iso: string) =>
  new Date(`${iso.slice(0, 10)}T12:00:00`).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });

export const duration = (minutes: number) => {
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  return h ? `${h}h ${String(m).padStart(2, "0")}m` : `${m}m`;
};

export const nextDay = (depart: string, arrive: string) => {
  const days = Math.round((Date.parse(arrive.slice(0, 10)) - Date.parse(depart.slice(0, 10))) / 86_400_000);
  return days > 0 ? `+${days}` : "";
};

export const MODE_ICON: Record<string, string> = { flight: "✈️", train: "🚆", bus: "🚌" };
export const MODE_LABEL: Record<string, string> = { flight: "Flight", train: "Train", bus: "Bus" };
