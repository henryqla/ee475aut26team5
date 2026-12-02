package uw.edu.roadqualitymapper.ui.screens

import android.Manifest
import android.annotation.SuppressLint
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.Paint
import android.graphics.RadialGradient
import android.graphics.Shader
import android.os.Looper
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.derivedStateOf
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.toArgb
import androidx.compose.ui.layout.onSizeChanged
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.unit.IntSize
import androidx.compose.ui.unit.dp
import com.google.android.gms.location.FusedLocationProviderClient
import com.google.android.gms.location.LocationCallback
import com.google.android.gms.location.LocationRequest
import com.google.android.gms.location.LocationResult
import com.google.android.gms.location.LocationServices
import com.google.android.gms.location.Priority
import com.google.android.gms.maps.CameraUpdateFactory
import com.google.android.gms.maps.model.BitmapDescriptorFactory
import com.google.android.gms.maps.model.CameraPosition
import com.google.android.gms.maps.model.JointType
import com.google.android.gms.maps.model.LatLng
import com.google.android.gms.maps.model.RoundCap
import com.google.android.gms.maps.model.StrokeStyle
import com.google.android.gms.maps.model.StyleSpan
import com.google.android.gms.tasks.CancellationTokenSource
import com.google.android.gms.tasks.Task
import com.google.maps.android.compose.CameraMoveStartedReason
import com.google.maps.android.compose.ComposeMapColorScheme
import com.google.maps.android.compose.GoogleMap
import com.google.maps.android.compose.GoogleMapComposable
import com.google.maps.android.compose.MapUiSettings
import com.google.maps.android.compose.Marker
import com.google.maps.android.compose.Polyline
import com.google.maps.android.compose.rememberCameraPositionState
import com.google.maps.android.compose.rememberUpdatedMarkerState
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withPermit
import uw.edu.roadqualitymapper.BuildConfig
import uw.edu.roadqualitymapper.data.AppSettings
import uw.edu.roadqualitymapper.data.ColorMode
import uw.edu.roadqualitymapper.data.EventClass
import uw.edu.roadqualitymapper.data.EventSpot
import uw.edu.roadqualitymapper.data.RoadPiece
import uw.edu.roadqualitymapper.data.RoadPieceKind
import uw.edu.roadqualitymapper.data.TripUploader
import uw.edu.roadqualitymapper.data.shortMessage
import uw.edu.roadqualitymapper.data.supabase.SupabaseConnection
import uw.edu.roadqualitymapper.data.supabase.SupabaseTripRepository
import uw.edu.roadqualitymapper.ui.RoadQualityTiles
import uw.edu.roadqualitymapper.ui.RoadTile
import uw.edu.roadqualitymapper.ui.RoughnessScale
import uw.edu.roadqualitymapper.ui.TileData
import uw.edu.roadqualitymapper.ui.boxAround
import uw.edu.roadqualitymapper.ui.headingDirection
import uw.edu.roadqualitymapper.ui.joinPieces
import uw.edu.roadqualitymapper.ui.linePath
import uw.edu.roadqualitymapper.ui.metersFromPath
import uw.edu.roadqualitymapper.ui.metersToPixels
import uw.edu.roadqualitymapper.ui.SpotDot
import uw.edu.roadqualitymapper.ui.eventDotBitmap
import uw.edu.roadqualitymapper.ui.eventMarkerHue
import uw.edu.roadqualitymapper.ui.spotDots
import uw.edu.roadqualitymapper.ui.nextBand
import uw.edu.roadqualitymapper.ui.roughnessColor
import uw.edu.roadqualitymapper.ui.shiftPathRight
import uw.edu.roadqualitymapper.ui.shiftRight
import uw.edu.roadqualitymapper.ui.standInFor
import uw.edu.roadqualitymapper.ui.tilesCovering
import uw.edu.roadqualitymapper.ui.zoomBand
import uw.edu.roadqualitymapper.ui.theme.LocalDarkTheme
import kotlin.coroutines.resume
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.roundToInt

private val UW_CAMPUS = LatLng(47.6553, -122.3035)
private const val DEFAULT_ZOOM = 14f

/**
 * Road lines are shown at every zoom, so you can always see where there's data. Pothole and
 * speed bump pins only from this zoom in: further out they'd pile on top of each other. At zoom
 * 13 a phone screen shows about 5 × 10 km.
 */
private const val MIN_EVENT_MARKER_ZOOM = 13f

/**
 * The map only shows trips that started on or after this (epoch ms): 19 Nov 2026, Seattle time,
 * the first drive with the board firmly mounted. Older drives stay in the database.
 */
private const val MAP_DRIVES_SINCE_MS = 1_795_075_200_000L

/** Tiles loading at once (see RoadQualityTiles.kt). The rest wait their turn, the screen's first. */
private const val MAX_PARALLEL_TILE_LOADS = 4

/** The Road quality tiles to load, in order (see wantedTiles in MapScreen). */
private data class WantedTiles(
    val visible: List<RoadTile>,     // on screen
    val ring: List<RoadTile>,        // one tile around the screen
    val nextBands: List<RoadTile>,   // the screen at the zoom bands just in and out
)

/**
 * Road quality lines snapped to a road (ROAD pieces) are as wide as the lanes in their direction:
 * lanes × LANE_WIDTH_M × LANE_FILL, a little narrower than the lanes so the road's edges show.
 * One width covers every lane in that direction, since GPS can't tell lanes apart.
 */
private const val LANE_WIDTH_M = 3.3
private const val LANE_FILL = 0.9

/** CELL pieces (not on a matched road) have no lane count; about one lane. */
private const val CELL_LINE_WIDTH_M = 3.5

/**
 * On a two-way road, ROAD pieces lie on the road's center line, so each direction is moved to its
 * right by half its width plus this, leaving twice this between the two directions.
 * One-way roads (including each side of a divided highway) and CELL pieces are drawn where they are.
 */
private const val ROAD_SIDE_GAP_M = 0.25

/** So lines stay visible when zoomed out, where a few meters would be less than a pixel. */
private const val MIN_ROAD_LINE_WIDTH_DP = 4f

/**
 * How far event markers are drawn to the right of where the car was, so the two directions of a
 * road don't sit on top of each other. 0: raw GPS already puts the car in its own lane, and 3 m
 * pushed markers off the road.
 */
private const val DIRECTION_OFFSET_M = 0.0

@Composable
fun MapScreen(modifier: Modifier = Modifier) {
    val scope = rememberCoroutineScope()
    val repository = remember { if (SupabaseConnection.isConfigured) SupabaseTripRepository() else null }

    var pieces by remember { mutableStateOf(emptyList<RoadPiece>()) }
    var spots by remember { mutableStateOf(emptyList<EventSpot>()) }
    var status by remember { mutableStateOf("") }

    var mapSize by remember { mutableStateOf(IntSize.Zero) }
    val cameraPositionState = rememberCameraPositionState {
        position = CameraPosition.fromLatLngZoom(UW_CAMPUS, DEFAULT_ZOOM)
    }
    val density = LocalDensity.current.density
    val colorMode by AppSettings.colorMode.collectAsState()

    // The user's location: a glowing blue dot on the map (MyLocationDot), and where the map opens.
    // Needs the location permission, which Start trip asks for; until then the map opens at UW
    // without a dot. Checked again on every resume, since the permission dialog pauses the app.
    val context = LocalContext.current
    var hasLocation by remember { mutableStateOf(context.hasLocationPermission()) }
    LifecycleResumeEffect(Unit) {
        hasLocation = context.hasLocationPermission()
        onPauseOrDispose { }
    }
    // Location updates for the dot, only while the app is on screen.
    var myLocation by remember { mutableStateOf<LatLng?>(null) }
    LifecycleResumeEffect(hasLocation) {
        val client = LocationServices.getFusedLocationProviderClient(context)
        val callback = object : LocationCallback() {
            override fun onLocationResult(result: LocationResult) {
                result.lastLocation?.let { myLocation = LatLng(it.latitude, it.longitude) }
            }
        }
        if (hasLocation) client.startUpdates(callback)
        onPauseOrDispose { client.removeLocationUpdates(callback) }
    }
    // Once per app run (the map tab stays alive while the app is open), and not if the user has
    // already moved the map.
    var centeredOnUser by rememberSaveable { mutableStateOf(false) }
    LaunchedEffect(hasLocation) {
        if (!hasLocation || centeredOnUser) return@LaunchedEffect
        val here = currentLocation(context) ?: return@LaunchedEffect
        if (myLocation == null) myLocation = here
        centeredOnUser = true
        if (cameraPositionState.cameraMoveStartedReason == CameraMoveStartedReason.GESTURE) return@LaunchedEffect
        cameraPositionState.move(CameraUpdateFactory.newLatLngZoom(here, DEFAULT_ZOOM))
    }

    // Asks the tile loading below to check the screen's tiles again without the map moving: tiles
    // older than 5 minutes are reloaded (RoadQualityTiles.isFresh). On every return to the app, and
    // when this phone has uploaded a drive (then every tile counts as out of date).
    var refreshRequests by remember { mutableIntStateOf(0) }
    LifecycleResumeEffect(Unit) {
        refreshRequests++
        onPauseOrDispose { }
    }
    LaunchedEffect(Unit) {
        TripUploader.status.collect { upload ->
            if (upload.uploaded > 0) {
                RoadQualityTiles.markAllStale()
                refreshRequests++
            }
        }
    }

    // Road quality, in tiles (RoadQualityTiles.kt). Each time the map stops moving: show the tiles
    // already loaded around the screen, then load the missing ones, the screen's first, then a
    // ring around it, then the screen at the zoom bands just in and out. Requests go in that order
    // (the Semaphore is first come, first served). A tile that has started loading always finishes
    // (it's kept for later);
    // tiles still waiting their turn are dropped if the map has moved away from them.
    // Starts before the map has finished drawing, so both happen at once.
    LaunchedEffect(mapSize) {
        if (mapSize == IntSize.Zero) return@LaunchedEffect
        if (repository == null) {
            status = NOT_CONFIGURED
            return@LaunchedEffect
        }
        val loads = this
        val requestSlots = Semaphore(MAX_PARALLEL_TILE_LOADS)
        val queued = HashMap<RoadTile, Job>()    // waiting for a request slot
        val loading = HashSet<RoadTile>()        // request sent
        var lastError: String? = null

        /**
         * The tiles to load, in this order: the screen's, the ring of tiles around them, then the
         * screen at the zoom bands just in and out (so zooming usually finds its tiles ready).
         */
        fun wantedTiles(): WantedTiles {
            val camera = cameraPositionState.position
            val band = zoomBand(camera.zoom)
            val screenRadiusM = max(mapSize.width, mapSize.height) / 2.0 /
                metersToPixels(1.0, camera.zoom, camera.target.latitude, density)
            val screen = boxAround(camera.target, screenRadiusM)
            val visible = tilesCovering(screen, band)
            val nextBands = listOfNotNull(nextBand(camera.zoom, ZOOM_STEP), nextBand(camera.zoom, -ZOOM_STEP))
            return WantedTiles(
                visible = visible,
                ring = tilesCovering(screen, band, ring = 1) - visible.toSet(),
                nextBands = nextBands.flatMap { tilesCovering(screen, it) },
            )
        }

        /**
         * Draws what's loaded for the screen and the ring around it (a piece in two tiles once).
         * A tile that hasn't loaded yet shows another zoom band's lines there meanwhile.
         */
        fun show() {
            val (visible, ring) = wantedTiles()
            val tiles = (visible + ring).mapNotNull { RoadQualityTiles.loaded[it] ?: standInFor(it) }
            pieces = tiles.flatMap { it.pieces }.distinctBy { it.pieceId }
            spots = tiles.flatMap { it.spots }.distinctBy { Triple(it.lat, it.lon, it.eventClass) }
            status = when {
                lastError != null -> "Couldn't load: $lastError"
                visible.any { it !in RoadQualityTiles.loaded } -> "Loading…"
                pieces.isEmpty() && spots.isEmpty() -> "No drives here yet"
                else -> ""
            }
        }

        // A loaded tile that's out of date is loaded again; its old data stays on screen meanwhile.
        fun load(tile: RoadTile) {
            if (RoadQualityTiles.isFresh(tile) || tile in queued || tile in loading) return
            queued[tile] = loads.launch {
                try {
                    requestSlots.withPermit {
                        queued.remove(tile)
                        loading += tile
                        try {
                            RoadQualityTiles.loaded[tile] = loadTile(repository, tile)
                            lastError = null
                        } catch (e: CancellationException) {
                            throw e
                        } catch (e: Exception) {
                            // Not kept, so the next time the map stops it's tried again.
                            lastError = e.shortMessage()
                        } finally {
                            loading -= tile
                        }
                    }
                    // Redraw only if this tile changes what's on screen: it's one of the current
                    // tiles, or one of those is still missing (this tile may stand in for it).
                    // A zoom-level prefetch usually isn't, and redrawing would only cost time.
                    val (visible, ring) = wantedTiles()
                    val current = visible + ring
                    if (tile in current || current.any { it !in RoadQualityTiles.loaded }) show()
                } finally {
                    queued.remove(tile)
                }
            }
        }

        fun loadAroundScreen() {
            val (visible, ring, nextBands) = wantedTiles()
            val wanted = (visible + ring + nextBands).toSet()
            // Tiles still waiting their turn that the map has moved away from: drop them, so the
            // ones needed now go first.
            queued.filterKeys { it !in wanted }.values.forEach { it.cancel() }
            visible.forEach(::load)
            ring.forEach(::load)
            nextBands.forEach(::load)
            show()
        }

        // Also when the map hasn't moved: back from another app, or a drive just uploaded.
        launch {
            snapshotFlow { refreshRequests }.collect {
                if (!cameraPositionState.isMoving) loadAroundScreen()
            }
        }

        // Each time the map comes to rest somewhere new. Null while it moves, so nothing loads
        // mid-gesture. Watching the position too catches a move made before the map was ready
        // (opening at the user's location), which never sets isMoving.
        snapshotFlow { if (cameraPositionState.isMoving) null else cameraPositionState.position }.collect { resting ->
            if (resting != null) loadAroundScreen()
        }
    }

    // Line widths depend on the zoom and, a little, on the latitude. Read through derivedStateOf,
    // in steps, so the lines are redrawn only when the zoom changes by a step: panning or turning
    // the map doesn't redraw this whole screen on every frame.
    val zoom by remember {
        derivedStateOf { floor(cameraPositionState.position.zoom / ZOOM_STEP) * ZOOM_STEP }
    }
    val latitude by remember {
        derivedStateOf { cameraPositionState.position.target.latitude.roundToInt().toDouble() }
    }
    // Each line has its own width on the ground (see lineWidthM).
    val pixelsPerMeter = metersToPixels(1.0, zoom, latitude, density)
    val minLineWidthPx = MIN_ROAD_LINE_WIDTH_DP * density
    // Road quality pieces joined into as few lines as possible (RoadLines.kt), redone only when
    // the pieces change.
    val roadLines = remember(pieces) { joinPieces(pieces) }
    // Only potholes and speed bumps are shown; unknown bumps stay in the data for tuning.
    val shownSpots = remember(spots) { spots.filter { it.eventClass != EventClass.UNKNOWN } }
    // Zoomed out: merged again only every half zoom level, not on every step of a pinch.
    val dotZoom = floor(zoom * 2f) / 2f
    val dots = remember(shownSpots, dotZoom) { spotDots(shownSpots, dotZoom) }
    Box(modifier.onSizeChanged { mapSize = it }) {
        GoogleMap(
            modifier = Modifier.fillMaxSize(),
            cameraPositionState = cameraPositionState,
            // Google's compass can only sit in the top-left; ours (below) sits above the zoom buttons.
            uiSettings = MapUiSettings(compassEnabled = false),
            // Light or dark map with the app's theme (Settings > Theme), not the phone's.
            mapColorScheme = if (LocalDarkTheme.current) ComposeMapColorScheme.DARK else ComposeMapColorScheme.LIGHT,
            // Tapping a road shows its roughness. The lines themselves aren't clickable, since one
            // line covers many pieces.
            onMapClick = { point ->
                pieceAt(point, pieces, pixelsPerMeter, density)?.let { piece ->
                    status = "%.3f g · %d drive(s)".format(piece.roughness, piece.drives)
                }
            },
        ) {
            // Keyed by each line's first piece, so when a tile loads, the lines already drawn
            // stay as they are and only new or longer ones are redrawn.
            roadLines.forEach { line ->
                key(line.first().pieceId) {
                    RoadLineOnMap(line, max((line.first().lineWidthM() * pixelsPerMeter).toFloat(), minLineWidthPx), colorMode)
                }
            }
            // Pins zoomed in; further out, small dots, merged where they'd overlap (EventDots.kt).
            if (zoom >= MIN_EVENT_MARKER_ZOOM) {
                shownSpots.forEach { spot ->
                    key(spot.lat, spot.lon, spot.eventClass) { EventSpotMarker(spot, colorMode) }
                }
            } else {
                dots.forEach { dot ->
                    key(dot.eventClass, dot.lat, dot.lon) { EventDotMarker(dot, colorMode, density) }
                }
            }
            myLocation?.let { MyLocationDot(it, density) }
        }

        NorthButton(
            bearing = { cameraPositionState.position.bearing },
            onClick = {
                scope.launch {
                    val northUp = CameraPosition.Builder(cameraPositionState.position).bearing(0f).build()
                    cameraPositionState.animate(CameraUpdateFactory.newCameraPosition(northUp))
                }
            },
            modifier = Modifier
                .align(Alignment.BottomEnd)
                .padding(end = NORTH_BUTTON_END_PADDING, bottom = NORTH_BUTTON_BOTTOM_PADDING),
        )

        // What the colors mean, in the current color-blind mode. Bottom center, between Google's
        // logo (bottom left, which must stay visible) and the zoom buttons (bottom right).
        MapLegend(colorMode, Modifier.align(Alignment.BottomCenter).padding(12.dp))

        if (status.isNotEmpty()) {
            MapOverlayCard(Modifier.align(Alignment.TopCenter).fillMaxWidth().padding(10.dp)) {
                Text(status, style = MaterialTheme.typography.bodyMedium)
            }
        }
    }
}

/** The rounded card that floats over the map, in the app's card style. */
@Composable
private fun MapOverlayCard(modifier: Modifier = Modifier, content: @Composable () -> Unit) {
    Surface(
        modifier = modifier,
        shape = RoundedCornerShape(14.dp),
        color = MaterialTheme.colorScheme.surfaceContainerLowest,
        border = BorderStroke(0.5.dp, MaterialTheme.colorScheme.outlineVariant),
    ) {
        Box(Modifier.padding(horizontal = 12.dp, vertical = 8.dp)) { content() }
    }
}

/** Smooth to rough, as a small color bar. */
@Composable
private fun MapLegend(colorMode: ColorMode, modifier: Modifier = Modifier) {
    val dark = LocalDarkTheme.current
    val steps = remember(colorMode, dark) {
        (0 until LEGEND_STEPS).map { i ->
            val roughness = RoughnessScale.SMOOTHEST +
                (RoughnessScale.VERY_ROUGH - RoughnessScale.SMOOTHEST) * i / (LEGEND_STEPS - 1)
            roughnessColor(roughness, colorMode, dark)
        }
    }
    MapOverlayCard(modifier) {
        Column(Modifier.width(IntrinsicSize.Max), verticalArrangement = Arrangement.spacedBy(3.dp)) {
            Row(Modifier.fillMaxWidth().height(8.dp).clip(RoundedCornerShape(4.dp))) {
                steps.forEach { Box(Modifier.weight(1f).fillMaxHeight().background(it)) }
            }
            Row(Modifier.fillMaxWidth()) {
                Text("Smooth", style = MaterialTheme.typography.labelSmall, modifier = Modifier.weight(1f))
                Text("Rough", style = MaterialTheme.typography.labelSmall)
            }
            // Road quality lines follow OpenStreetMap roads, whose licence (ODbL) requires this.
            Text(
                "© OpenStreetMap contributors",
                style = MaterialTheme.typography.labelSmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                softWrap = false,
            )
        }
    }
}

private const val LEGEND_STEPS = 12

/** Zoom levels are rounded down to this step for line widths (about 7% wider per step). */
private const val ZOOM_STEP = 0.1f

// Lines the north button up above Google's +/− zoom buttons in the bottom-right corner.
private val NORTH_BUTTON_END_PADDING = 12.dp
private val NORTH_BUTTON_BOTTOM_PADDING = 112.dp
private val NORTH_BUTTON_SIZE = 40.dp

/**
 * Turns the map back to north up. The needle turns with the map so it always points north, like
 * the compass in Google Maps; red is the north end. [bearing] is read while drawing, so turning
 * the map only redraws the needle, not the screen.
 */
@Composable
private fun NorthButton(bearing: () -> Float, onClick: () -> Unit, modifier: Modifier = Modifier) {
    Surface(
        onClick = onClick,
        shape = CircleShape,
        color = MaterialTheme.colorScheme.surfaceContainerLowest,
        border = BorderStroke(0.5.dp, MaterialTheme.colorScheme.outlineVariant),
        modifier = modifier.size(NORTH_BUTTON_SIZE),
    ) {
        Canvas(
            Modifier
                .padding(8.dp)
                // The map turned clockwise by the bearing, so north is that far counterclockwise.
                .graphicsLayer { rotationZ = -bearing() }
                .semantics { contentDescription = "Turn map to north" }
        ) {
            val midX = size.width / 2
            val midY = size.height / 2
            val halfWidth = size.width * 0.22f
            drawPath(
                Path().apply {
                    moveTo(midX, 0f)
                    lineTo(midX + halfWidth, midY)
                    lineTo(midX - halfWidth, midY)
                    close()
                },
                color = Color(0xFFE53935),
            )
            drawPath(
                Path().apply {
                    moveTo(midX, size.height)
                    lineTo(midX + halfWidth, midY)
                    lineTo(midX - halfWidth, midY)
                    close()
                },
                color = Color(0xFF9E9E9E),
            )
        }
    }
}

private const val NOT_CONFIGURED = "Server not set up"

/** One tile's road pieces and pins, both requests at once. Debug builds count fake trips too. */
private suspend fun loadTile(repository: SupabaseTripRepository, tile: RoadTile): TileData = coroutineScope {
    val box = tile.box
    val pieces = async {
        repository.roadQuality(box, tile.band.pieceM, includeFake = BuildConfig.DEBUG, sinceMs = MAP_DRIVES_SINCE_MS)
    }
    val spots = async {
        if (tile.band.withEvents) {
            repository.eventsInArea(box, includeFake = BuildConfig.DEBUG, sinceMs = MAP_DRIVES_SINCE_MS)
        } else {
            emptyList()
        }
    }
    TileData(pieces.await(), spots.await())
}

/**
 * Pieces of road joined end to end (joinPieces in RoadLines.kt), drawn as one
 * line with each piece in its own color. Snapped pieces on a two-way road are moved to their
 * direction's side of the road. Not clickable: a tap is matched to its piece in onMapClick.
 */
@Composable
@GoogleMapComposable
private fun RoadLineOnMap(line: List<RoadPiece>, lineWidthPx: Float, colorMode: ColorMode) {
    val points = remember(line) { drawnPath(line.first(), linePath(line)) }
    // One span per piece, covering that piece's steps along the line.
    val dark = LocalDarkTheme.current
    val spans = remember(line, colorMode, dark) {
        line.map { piece ->
            val color = roughnessColor(piece.roughness, colorMode, dark).toArgb()
            StyleSpan(StrokeStyle.colorBuilder(color).build(), (piece.path.size - 1).toDouble())
        }
    }
    Polyline(
        points = points,
        spans = spans,
        width = lineWidthPx,
        startCap = RoundCap(),
        endCap = RoundCap(),
        jointType = JointType.ROUND,
    )
}

/**
 * Where a path of [piece]'s kind is drawn: on a two-way road, moved to its direction's side.
 * [path] is the piece's own path, or a whole line of pieces like it.
 */
private fun drawnPath(piece: RoadPiece, path: List<LatLng>): List<LatLng> =
    if (piece.kind == RoadPieceKind.ROAD && piece.oneway == false) {
        shiftPathRight(path, piece.lineWidthM() / 2 + ROAD_SIDE_GAP_M)
    } else {
        path
    }

/**
 * The piece drawn under a tap at [point], or null if the tap missed every road. Measured from
 * where each line is drawn, so a tap picks the right direction of a two-way road.
 */
private fun pieceAt(point: LatLng, pieces: List<RoadPiece>, pixelsPerMeter: Float, density: Float): RoadPiece? {
    val toleranceM = TAP_TOLERANCE_DP * density / pixelsPerMeter
    return pieces
        .map { piece -> piece to metersFromPath(point, drawnPath(piece, piece.path.map { LatLng(it.lat, it.lon) })) }
        .filter { (piece, meters) -> meters <= piece.lineWidthM() / 2 + toleranceM }
        .minByOrNull { (_, meters) -> meters }
        ?.first
}

/** How far from a road a tap still counts as on it, beyond the line itself. */
private const val TAP_TOLERANCE_DP = 12

/**
 * The user's location: a bright blue dot with a soft glow around it, so it stands out from the
 * map's flat colors. Drawn above the road lines.
 */
@Composable
@GoogleMapComposable
private fun MyLocationDot(position: LatLng, density: Float) {
    val dark = LocalDarkTheme.current
    val icon = remember(density, dark) { BitmapDescriptorFactory.fromBitmap(glowingDot(density, dark)) }
    Marker(
        state = rememberUpdatedMarkerState(position),
        icon = icon,
        anchor = Offset(0.5f, 0.5f),
        zIndex = MY_LOCATION_Z_INDEX,
        onClick = { true },   // no info window
    )
}

private const val MY_LOCATION_Z_INDEX = 10f

/** The dot's picture: glow, white ring, then a core lit from the middle, like a lamp. */
private fun glowingDot(density: Float, dark: Boolean): Bitmap {
    val sizePx = (GLOW_RADIUS_DP * 2 * density).toInt()
    val center = sizePx / 2f
    val bitmap = Bitmap.createBitmap(sizePx, sizePx, Bitmap.Config.ARGB_8888)
    val canvas = android.graphics.Canvas(bitmap)
    val blue = if (dark) 0xFF4DA3FF.toInt() else 0xFF1A73E8.toInt()
    val glow = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        shader = RadialGradient(
            center, center, center,
            intArrayOf(withAlpha(blue, 0.55f), withAlpha(blue, 0.25f), withAlpha(blue, 0f)),
            floatArrayOf(0.25f, 0.55f, 1f),
            Shader.TileMode.CLAMP,
        )
    }
    canvas.drawCircle(center, center, center, glow)
    canvas.drawCircle(center, center, RING_RADIUS_DP * density, Paint(Paint.ANTI_ALIAS_FLAG).apply { color = 0xFFFFFFFF.toInt() })
    val coreRadius = CORE_RADIUS_DP * density
    val core = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        shader = RadialGradient(
            center, center, coreRadius,
            intArrayOf(0xFFB8DCFF.toInt(), blue),
            floatArrayOf(0f, 1f),
            Shader.TileMode.CLAMP,
        )
    }
    canvas.drawCircle(center, center, coreRadius, core)
    return bitmap
}

private const val GLOW_RADIUS_DP = 22f
private const val RING_RADIUS_DP = 9f
private const val CORE_RADIUS_DP = 7f

private fun withAlpha(color: Int, alpha: Float): Int =
    ((alpha * 255).toInt() shl 24) or (color and 0x00FFFFFF)

/** Width on the ground: the lanes in the piece's direction for ROAD pieces, about one lane for CELL. */
private fun RoadPiece.lineWidthM(): Double =
    if (kind == RoadPieceKind.ROAD) (lanesDir ?: 1).coerceIn(1, 8) * LANE_WIDTH_M * LANE_FILL else CELL_LINE_WIDTH_M

/** A pothole or speed bump spot, merged over every drive that hit it. */
@Composable
@GoogleMapComposable
private fun EventSpotMarker(spot: EventSpot, colorMode: ColorMode) {
    val position = remember(spot) {
        val point = LatLng(spot.lat, spot.lon)
        // On its direction's side of the road, like the road pieces. No heading: leave it centered.
        spot.headingDeg?.let { shiftRight(point, headingDirection(it), DIRECTION_OFFSET_M) } ?: point
    }
    EventMarker(colorMode = colorMode, eventClass = spot.eventClass, position = position, snippet = spotSnippet(spot))
}

/** What tapping a spot's pin or dot says about it. */
private fun spotSnippet(spot: EventSpot): String =
    // 0 g means no device reading (an older hand label), so no g is shown then.
    "Hit by %d of %d drives".format(spot.hits, spot.passes) +
        (if (spot.maxPeakZ > 0) " · %.1f g".format(spot.maxPeakZ) else "")

private fun eventTitle(eventClass: EventClass): String = when (eventClass) {
    EventClass.POTHOLE -> "Pothole"
    EventClass.SPEED_BUMP -> "Speed bump"
    EventClass.UNKNOWN -> "Bump"
}

/**
 * Zoomed out: a small dot for one spot, or a bigger one with a count for several merged
 * (EventDots.kt), in the same color as the pins. Drawn above the roads, below the location dot.
 */
@Composable
@GoogleMapComposable
private fun EventDotMarker(dot: SpotDot, colorMode: ColorMode, density: Float) {
    val count = dot.spots.size
    val color = android.graphics.Color.HSVToColor(floatArrayOf(eventMarkerHue(dot.eventClass, colorMode), 0.85f, 0.9f))
    val icon = remember(color, count, density) { BitmapDescriptorFactory.fromBitmap(eventDotBitmap(color, count, density)) }
    val single = dot.spots.singleOrNull()
    val plural = if (dot.eventClass == EventClass.SPEED_BUMP) "speed bumps" else "potholes"
    Marker(
        state = rememberUpdatedMarkerState(LatLng(dot.lat, dot.lon)),
        icon = icon,
        anchor = Offset(0.5f, 0.5f),
        zIndex = EVENT_DOT_Z_INDEX,
        title = if (single != null) eventTitle(dot.eventClass) else "$count $plural",
        snippet = single?.let(::spotSnippet) ?: "Zoom in to see each one",
    )
}

private const val EVENT_DOT_Z_INDEX = 5f

/** A pothole or speed bump pin, colored for the chosen color mode (see eventMarkerHue). */
@Composable
@GoogleMapComposable
private fun EventMarker(colorMode: ColorMode, eventClass: EventClass, position: LatLng, snippet: String) {
    val hue = eventMarkerHue(eventClass, colorMode)
    Marker(
        state = rememberUpdatedMarkerState(position = position),
        title = eventTitle(eventClass),
        snippet = snippet,
        icon = BitmapDescriptorFactory.defaultMarker(hue),
    )
}

private fun Context.hasLocationPermission() =
    listOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION)
        .any { ContextCompat.checkSelfPermission(this, it) == PackageManager.PERMISSION_GRANTED }

/**
 * Where the phone is, or null if it can't tell. The last known location if there is one
 * (instant), otherwise a fresh fix. Only called with the location permission.
 */
@SuppressLint("MissingPermission")
private suspend fun currentLocation(context: Context): LatLng? {
    val client = LocationServices.getFusedLocationProviderClient(context)
    val location = client.lastLocation.awaitOrNull()
        ?: client.getCurrentLocation(Priority.PRIORITY_BALANCED_POWER_ACCURACY, CancellationTokenSource().token)
            .awaitOrNull()
    return location?.let { LatLng(it.latitude, it.longitude) }
}

/** The task's result, or null if it failed. */
private suspend fun <T> Task<T>.awaitOrNull(): T? = suspendCancellableCoroutine { continuation ->
    addOnCompleteListener { task -> continuation.resume(if (task.isSuccessful) task.result else null) }
}

/** Location updates every couple of seconds for the dot. Only called with the location permission. */
@SuppressLint("MissingPermission")
private fun FusedLocationProviderClient.startUpdates(callback: LocationCallback) {
    val request = LocationRequest.Builder(Priority.PRIORITY_HIGH_ACCURACY, MY_LOCATION_INTERVAL_MS).build()
    requestLocationUpdates(request, callback, Looper.getMainLooper())
}

private const val MY_LOCATION_INTERVAL_MS = 2_000L
