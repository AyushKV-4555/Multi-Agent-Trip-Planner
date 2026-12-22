import L from "leaflet";
import "leaflet/dist/leaflet.css";
import { useEffect, useMemo, useState } from "react";
import { MapContainer, Marker, Polyline, Popup, TileLayer, useMap } from "react-leaflet";
import type { MapData } from "../api";
import { day, dayColour, time } from "../format";

const stopIcon = (n: number, colour: string) =>
  L.divIcon({ className: "", html: `<div class="stop-marker" style="background:${colour}">${n}</div>`,
              iconSize: [26, 26], iconAnchor: [13, 13] });
const hotelIcon = L.divIcon({ className: "", html: `<div class="hotel-marker">🏨</div>`,
                              iconSize: [24, 24], iconAnchor: [12, 12] });

function FitBounds({ points }: { points: [number, number][] }) {
  const map = useMap();
  useEffect(() => {
    if (points.length) map.fitBounds(L.latLngBounds(points), { padding: [30, 30], maxZoom: 14 });
  }, [map, points]);
  return null;
}

export function TripMap({ data }: { data: MapData }) {
  const days = useMemo(() => [...new Set(data.stops.map((s) => s.day))].sort((a, b) => a - b), [data]);
  const [only, setOnly] = useState<number | null>(null);
  const stops = data.stops.filter((s) => only === null || s.day === only);
  const points = useMemo<[number, number][]>(() => {
    const p: [number, number][] = stops.map((s) => [s.lat, s.lon]);
    if (data.hotel) p.push([data.hotel.lat, data.hotel.lon]);
    return p.length ? p : [[data.destination.lat, data.destination.lon]];
  }, [data, only]);

  return (
    <div className="flex h-full flex-col gap-2">
      <div className="flex flex-wrap gap-1.5 text-xs">
        <button onClick={() => setOnly(null)}
          className={`rounded-full border px-2.5 py-1 ${only === null ? "border-stone-800 bg-stone-800 text-white" : "border-stone-300 bg-white"}`}>
          All days
        </button>
        {days.map((d) => (
          <button key={d} onClick={() => setOnly(d)}
            className="rounded-full border px-2.5 py-1"
            style={only === d ? { background: dayColour(d), borderColor: dayColour(d), color: "white" }
                              : { borderColor: dayColour(d), color: dayColour(d), background: "white" }}>
            Day {d}
          </button>
        ))}
      </div>
      <div className="min-h-[420px] flex-1 overflow-hidden rounded-xl border border-stone-200">
        <MapContainer center={[data.destination.lat, data.destination.lon]} zoom={12} className="h-full w-full"
          scrollWheelZoom>
          <TileLayer url="https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
            attribution='&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors' />
          <FitBounds points={points} />
          {data.hotel && (
            <Marker position={[data.hotel.lat, data.hotel.lon]} icon={hotelIcon}>
              <Popup><b>{data.hotel.name}</b><br />{"★".repeat(data.hotel.stars)} · {data.hotel.area}</Popup>
            </Marker>
          )}
          {days.filter((d) => only === null || d === only).map((d) => {
            const route = data.stops.filter((s) => s.day === d).map((s): [number, number] => [s.lat, s.lon]);
            const path: [number, number][] = data.hotel ? [[data.hotel.lat, data.hotel.lon], ...route] : route;
            return <Polyline key={d} positions={path} pathOptions={{ color: dayColour(d), weight: 3, opacity: 0.7, dashArray: "6 6" }} />;
          })}
          {stops.map((s) => (
            <Marker key={`${s.day}-${s.order}`} position={[s.lat, s.lon]} icon={stopIcon(s.order, dayColour(s.day))}>
              <Popup>
                <b>{s.name}</b><br />Day {s.day}, {day(s.date)} at {time(s.start)}
                {s.category && <><br /><span style={{ color: "#78716c" }}>{s.category}</span></>}
              </Popup>
            </Marker>
          ))}
        </MapContainer>
      </div>
      <p className="text-xs text-stone-400">
        Numbers are the order of visits each day; dashed lines start from the hotel. Straight lines, not roads.
      </p>
    </div>
  );
}
