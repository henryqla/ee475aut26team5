package uw.edu.roadqualitymapper.data

/**
 * Everything the app needs from the backend. The service and screens only use this interface,
 * so the Supabase backend (or any other) is one implementation, nothing else.
 *
 * Trip IDs are UUIDs made by the app, so trips can be recorded offline and uploaded later.
 * Uploads skip rows that are already stored, so retrying any upload is always safe.
 */
interface TripRepository {
    /** Must be uploaded before its segments and events (contract §7). */
    suspend fun uploadTrip(trip: Trip)
    suspend fun uploadSegments(trip: Trip, segments: List<Segment>)   // batched, ~60 at a time
    suspend fun uploadEvents(events: List<RoadEvent>)
    suspend fun endTrip(tripId: String, endTime: Long)

    // The map: every drive in [area] combined. [includeFake] also counts FAKE_ASSET / FAKE_DEVICE
    // data; [vehicleId] limits it to one vehicle (null = all of them); [sinceMs] to trips that
    // started at or after that time (epoch ms; null = all of them).
    /** Road pieces snapped to OpenStreetMap roads, [pieceM] meters long (longer when zoomed out). */
    suspend fun roadQuality(
        area: BoundingBox, pieceM: Int, includeFake: Boolean, vehicleId: String? = null, sinceMs: Long? = null,
    ): List<RoadPiece>
    suspend fun eventsInArea(
        area: BoundingBox, includeFake: Boolean, vehicleId: String? = null, sinceMs: Long? = null,
    ): List<EventSpot>

}
