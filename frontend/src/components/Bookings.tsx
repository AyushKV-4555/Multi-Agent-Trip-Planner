import { useEffect, useState } from "react";
import { cancelBooking, getBookings, type Booking } from "../api";
import { day, inr, MODE_ICON } from "../format";
import { ItineraryView } from "./Itinerary";
import { HotelCard, JourneyCard } from "./Steps";

/** My bookings: every confirmed trip, with details and cancellation (asks first). */
export function Bookings({ onOpen }: { onOpen: (conversationId: string) => void }) {
  const [bookings, setBookings] = useState<Booking[] | null>(null);
  const [open, setOpen] = useState<string | null>(null);
  const [confirming, setConfirming] = useState<Booking | null>(null);
  const [error, setError] = useState<string | null>(null);

  const load = () => getBookings().then(setBookings).catch((e) => setError(e.message));
  useEffect(() => { load(); }, []);

  const cancel = async (b: Booking) => {
    try {
      await cancelBooking(b.id);
      setConfirming(null);
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
  };

  return (
    <div className="mx-auto w-full max-w-4xl flex-1 overflow-y-auto p-4">
      <h2 className="mb-4 text-xl font-semibold text-slate-900">My bookings</h2>
      {error && <p className="mb-3 rounded-lg bg-rose-50 p-3 text-sm text-rose-800">{error}</p>}
      {bookings === null && <p className="text-sm text-slate-500">Loading…</p>}
      {bookings?.length === 0 && <p className="text-sm text-slate-500">No bookings yet. Plan a trip to get started.</p>}
      <div className="space-y-3">
        {bookings?.map((b) => (
          <div key={b.id} className="rounded-xl border border-slate-200 bg-white shadow-sm">
            <div className="flex flex-wrap items-center gap-3 p-4">
              <div className="mr-auto">
                <div className="text-xs font-medium tracking-wide text-slate-500">{b.id}</div>
                <div className="font-semibold text-slate-900">
                  {MODE_ICON[b.plan.outbound.mode]} {b.origin_name} → {b.destination_name}
                </div>
                <div className="text-sm text-slate-600">
                  {day(b.start_date)} – {day(b.end_date)} · {b.travellers} traveller(s) · {b.plan.hotel.name}
                </div>
              </div>
              <div className="text-right">
                <div className="text-lg font-bold tabular-nums">{inr(b.total)}</div>
                <div className="text-xs text-teal-700">Confirmed</div>
              </div>
              <button onClick={() => setOpen(open === b.id ? null : b.id)}
                className="rounded-lg border border-slate-300 px-3 py-1.5 text-sm hover:border-teal-600">
                {open === b.id ? "Hide" : "Details"}
              </button>
              <button onClick={() => setConfirming(b)}
                className="rounded-lg border border-rose-300 px-3 py-1.5 text-sm text-rose-700 hover:bg-rose-50">
                Cancel
              </button>
            </div>
            {open === b.id && (
              <div className="space-y-3 border-t border-slate-200 bg-slate-50 p-4">
                <JourneyCard t={b.plan.outbound} travellers={b.travellers} />
                <JourneyCard t={b.plan.inbound} travellers={b.travellers} />
                <HotelCard h={b.plan.hotel} nights={b.plan.budget.nights} />
                {b.plan.itinerary && <ItineraryView it={b.plan.itinerary} weather={b.plan.weather} />}
                {b.conversation_id && (
                  <button onClick={() => onOpen(b.conversation_id!)} className="text-sm text-teal-800 underline">
                    Open the planning conversation
                  </button>
                )}
              </div>
            )}
          </div>
        ))}
      </div>

      {confirming && (
        <div className="fixed inset-0 z-10 flex items-center justify-center bg-black/40 p-4" role="dialog" aria-modal="true">
          <div className="w-full max-w-sm rounded-xl bg-white p-5 shadow-xl">
            <h3 className="text-lg font-semibold text-slate-900">Cancel booking {confirming.id}?</h3>
            <p className="mt-1 text-sm text-slate-600">
              This removes the booking and its trip details permanently.
            </p>
            <div className="mt-4 flex justify-end gap-2">
              <button onClick={() => setConfirming(null)} className="rounded-lg px-3 py-2 text-sm text-slate-600 hover:underline">
                Keep it
              </button>
              <button onClick={() => cancel(confirming)}
                className="rounded-lg bg-rose-600 px-4 py-2 text-sm font-semibold text-white hover:bg-rose-700">
                Yes, cancel booking
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
