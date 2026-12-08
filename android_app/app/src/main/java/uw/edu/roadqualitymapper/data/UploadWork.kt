package uw.edu.roadqualitymapper.data

import android.content.Context
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import java.util.concurrent.TimeUnit

/** First retry after a failed upload; each retry after that waits twice as long (Android caps it at 5 h). */
private const val RETRY_DELAY_S = 30L

/**
 * Uploads handed to Android's WorkManager, so they happen even when the app isn't on screen, or
 * has been closed: Android runs the upload as soon as there's internet (screen off too), and tries
 * again later if it fails. Only force-stopping the app (Settings > Apps > Force stop) cancels it.
 *
 * Scheduled at app start, when a trip stops, and when an upload during a trip fails (so it goes as
 * soon as there's signal again). During a trip, the recording service also uploads every minute.
 */
object UploadWork {
    private const val NAME = "upload-trips"

    fun schedule(context: Context) {
        val request = OneTimeWorkRequestBuilder<UploadWorker>()
            .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
            .setBackoffCriteria(BackoffPolicy.EXPONENTIAL, RETRY_DELAY_S, TimeUnit.SECONDS)
            .build()
        // REPLACE, not KEEP: one already waiting may be hours into its retry delay (the server was
        // down). Cutting off a running upload is safe: uploads take turns and repeats are skipped.
        WorkManager.getInstance(context).enqueueUniqueWork(NAME, ExistingWorkPolicy.REPLACE, request)
    }
}

/** Runs one upload of everything not on Supabase yet; asks Android to retry later if it failed. */
class UploadWorker(context: Context, params: WorkerParameters) : CoroutineWorker(context, params) {
    override suspend fun doWork(): Result =
        if (TripUploader.uploadPending(applicationContext)) Result.success() else Result.retry()
}
