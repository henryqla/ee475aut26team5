package uw.edu.roadqualitymapper.ui

import android.graphics.Bitmap
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Typeface
import uw.edu.roadqualitymapper.data.EventClass
import uw.edu.roadqualitymapper.data.EventSpot
import kotlin.math.PI
import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.ln
import kotlin.math.pow
import kotlin.math.sin

/**
 * Zoomed out, potholes and speed bumps are small dots instead of pins, so they show where they
 * are without covering the roads. Dots that would overlap on screen are merged into one slightly
 * bigger dot with a count, so a well-driven area stays readable as data piles up.
 */

/** Spots closer together than about this on screen are merged into one dot. */
private const val MERGE_DISTANCE_DP = 24.0

/** One dot: one spot, or several of the same kind merged. At the members' average position. */
class SpotDot(val eventClass: EventClass, val lat: Double, val lon: Double, val spots: List<EventSpot>)

/**
 * [spots] grouped into dots at this [zoom]: a grid of MERGE_DISTANCE_DP squares on screen, one
 * dot per kind of event per square. Potholes and speed bumps are never merged with each other, so
 * every dot keeps its color. The same zoom always gives the same dots, so panning doesn't change them.
 */
fun spotDots(spots: List<EventSpot>, zoom: Float): List<SpotDot> {
    // Web-map pixels (dp) across the whole world at this zoom: 256 at zoom 0, doubling per level.
    val worldDp = 256.0 * 2.0.pow(zoom.toDouble())
    return spots
        .groupBy { spot ->
            val x = (spot.lon + 180.0) / 360.0 * worldDp
            val sinLat = sin(Math.toRadians(spot.lat))
            val y = (0.5 - ln((1 + sinLat) / (1 - sinLat)) / (4 * PI)) * worldDp
            Triple(spot.eventClass, floor(x / MERGE_DISTANCE_DP).toLong(), floor(y / MERGE_DISTANCE_DP).toLong())
        }
        .map { (key, members) ->
            SpotDot(key.first, members.map { it.lat }.average(), members.map { it.lon }.average(), members)
        }
}

/** Radius of a dot, in dp: small for one spot, a little bigger for more (room for the count). */
private fun dotRadiusDp(count: Int): Float = when {
    count <= 1 -> 4.5f
    count < 10 -> 8f
    count < 100 -> 10f
    else -> 11.5f
}

/** Around every dot, so it stands out from the road colors under it. */
private const val OUTLINE_DP = 1.5f

/** The count shown in a dot; past 99 it just says 99+. */
private fun countText(count: Int): String = if (count > 99) "99+" else count.toString()

/** A dot's picture: a white outline, the event's color, and the count if there's more than one. */
fun eventDotBitmap(color: Int, count: Int, density: Float): Bitmap {
    val radius = dotRadiusDp(count) * density
    val outline = OUTLINE_DP * density
    val size = ceil(2 * (radius + outline)).toInt()
    val center = size / 2f
    val bitmap = Bitmap.createBitmap(size, size, Bitmap.Config.ARGB_8888)
    val canvas = Canvas(bitmap)
    canvas.drawCircle(center, center, radius + outline, Paint(Paint.ANTI_ALIAS_FLAG).apply { this.color = 0xFFFFFFFF.toInt() })
    canvas.drawCircle(center, center, radius, Paint(Paint.ANTI_ALIAS_FLAG).apply { this.color = color })
    if (count > 1) {
        val text = countText(count)
        val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            this.color = 0xFFFFFFFF.toInt()
            typeface = Typeface.DEFAULT_BOLD
            textAlign = Paint.Align.CENTER
            // Fits the dot: smaller text for more digits.
            textSize = radius * if (text.length == 1) 1.1f else if (text.length == 2) 0.95f else 0.75f
        }
        // Vertically centered: the baseline sits half the text's height below the middle.
        val baseline = center - (paint.descent() + paint.ascent()) / 2
        canvas.drawText(text, center, baseline, paint)
    }
    return bitmap
}
