package uw.edu.roadqualitymapper

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import uw.edu.roadqualitymapper.data.EventClass
import uw.edu.roadqualitymapper.data.EventSpot
import uw.edu.roadqualitymapper.data.GpsFix
import uw.edu.roadqualitymapper.data.speedAdjustedRoughness
import uw.edu.roadqualitymapper.service.FixHistory
import uw.edu.roadqualitymapper.ui.spotDots
import kotlin.math.min
import kotlin.math.sqrt

/** The math that decides where each reading sits on the map, how rough it reads, and how pins merge. */
class CoreMathTest {

    private fun fix(t: Long, lat: Double, heading: Double?) =
        GpsFix(t = t, lat = lat, lon = -122.3, speedMps = 10.0, headingDeg = heading, accuracyM = 4.0)

    @Test
    fun locationIsInterpolatedBetweenFixes() {
        val fixes = FixHistory()
        fixes.add(fix(0, 47.000, heading = 350.0))
        fixes.add(fix(1_000, 47.001, heading = 10.0))

        val middle = fixes.at(500)!!
        assertEquals(47.0005, middle.lat, 1e-9)
        // 350° and 10° blend the short way round, to north, not to 180°.
        val heading = middle.headingDeg!!
        assertTrue("heading $heading", min(heading, 360 - heading) < 1e-6)

        // No fix within 2 s: no location rather than a wrong one.
        assertNull(fixes.at(5_000))
    }

    @Test
    fun roughnessIsScaledTo25Mph() {
        val at25Mph = 11.176
        // At 25 mph only the 0.015 g noise floor comes off.
        assertEquals(sqrt(0.05 * 0.05 - 0.015 * 0.015), speedAdjustedRoughness(0.05, at25Mph), 1e-12)
        // Below 10 mph counts as 10 mph.
        assertEquals(speedAdjustedRoughness(0.05, 4.4704), speedAdjustedRoughness(0.05, 1.0), 1e-12)
        // At the noise floor itself: nothing left.
        assertEquals(0.0, speedAdjustedRoughness(0.015, at25Mph), 1e-12)
    }

    private fun spot(lat: Double, eventClass: EventClass) = EventSpot(
        lat = lat, lon = -122.3035, eventClass = eventClass, headingDeg = null,
        hits = 1, passes = 1, lastT = 0, maxPeakZ = 1.0,
    )

    @Test
    fun nearbyDotsMergeButKindsStayApart() {
        // Two potholes about 5 m apart, zoomed out: one dot with both.
        val potholes = spotDots(listOf(spot(47.65530, EventClass.POTHOLE), spot(47.65534, EventClass.POTHOLE)), zoom = 10f)
        assertEquals(1, potholes.size)
        assertEquals(2, potholes.single().spots.size)

        // A pothole and a speed bump at the same spot: still two dots, so each keeps its color.
        val mixed = spotDots(listOf(spot(47.6553, EventClass.POTHOLE), spot(47.6553, EventClass.SPEED_BUMP)), zoom = 10f)
        assertEquals(2, mixed.size)
    }
}
