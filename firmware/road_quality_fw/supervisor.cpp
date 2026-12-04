/*
 * File:        supervisor.cpp
 * Authors:     Henry (owner); first draft written with Claude
 * Date:        2026-12-04
 * Version:     0.2.1-bench
 * Change:      0.2.1-bench (IMU temperature warning; owner approved the plan,
 *              2026-12-04): starts LED1 / LED2 (status_led_init()) before its
 *              loop. Each second the HLT line goes out, it turns imu_acq's
 *              temperature into a warning level (temp_level_next(): over
 *              TEMP_WARN_F, over TEMP_CRIT_F, back down TEMP_HYST_F below
 *              them), sets the LEDs to it, and sends a TEMP line right after
 *              HLT. While the IMU is down or in the safe state there is no new
 *              reading: no TEMP line, and the LEDs hold their last level. A
 *              warning only: no fault code, nothing else changes.
 *              0.2.0-bench (ble-event-link-handoff.md, request H; owner
 *              approved this file's edit, 2026-11-25): the inference task now
 *              also sends evt messages to ble_q and reports its drops in its
 *              heartbeat's ble_q_drops. HLT's ble_q_drops is now dsp's plus
 *              inference's, so a lost evt shows in HLT (B14, BLE-6). Nothing
 *              else changed.
 *              0.1.5-bench (training-live-inference-handoff.md, request F):
 *              the inference task is a fifth heartbeat sender. Its counters
 *              (inferences, inf_skips, last and longest Invoke time) go into
 *              HLT, and its out_q drops into out_q_drops. A model fault
 *              (F5-F8, carried in its heartbeat) never enters the safe state
 *              (owner, 2026-11-24): HLT goes on, followed each second by an
 *              FLT line with the model fault. enter_safe_state() and the F3/F4
 *              path are unchanged.
 *              0.1.4-bench (manual-recording-overhaul-handoff.md, request A):
 *              snap_drops removed with the snapshots. Nothing else changed.
 *              0.1.2-bench: HLT carried snap_drops (record builds).
 *              0.1.1-bench: IMU recovery. F1/F2 arrive as SYS_IMU_DOWN and no longer enter
 *              the safe state: imu_acq keeps running and retries. While down,
 *              FLT and IMU-down go out every second as before; on SYS_IMU_UP,
 *              HLT resumes and ble_link gets one IMU-up notice (retried each
 *              second until it fits in ble_q). HLT gains imu_recoveries.
 *              0.2.0-draft: BLE counters and IMU-down notices.
 * Description: supervisor task (core 0, lowest of our priorities). Wakes once
 *              per second with vTaskDelayUntil, drains sys_q without waiting,
 *              and sends one line: HLT when healthy, FLT while the IMU is down
 *              (recoverable) or after a fatal fault (F3/F4), which enters the
 *              one latched safe state until reset. While faulted it also sends
 *              an IMU-down notice to ble_link every second. While a model
 *              fault has stopped inference, HLT is followed by an FLT line
 *              with that fault (F5-F8) every second. Repeating them
 *              means a monitor opened late, or a phone that connects late,
 *              still sees the fault. Also owns the IMU temperature warning:
 *              a TEMP line after each HLT, and the level LED1 / LED2 show.
 */

// ============================================================================
// Includes
// ============================================================================

#include "esp_timer.h"
#include "config.h"
#include "types.h"
#include "status_led.h"
#include "supervisor.h"

// ============================================================================
// Prototypes
// ============================================================================

static void enter_safe_state(const app_ctx_t *ctx);
static temp_level_t temp_level_next(temp_level_t prev, float temp_f);

// ============================================================================
// Implementations
// ============================================================================

void sys_heartbeat(QueueHandle_t sys_q, sys_msg_t *hb) {
  hb->kind = SYS_HEARTBEAT;
  xQueueSend(sys_q, hb, 0);
}

void sys_fault_and_stop(QueueHandle_t sys_q, task_id_t task, fault_code_t code) {
  sys_msg_t m = {};
  m.kind = SYS_FAULT;
  m.task = task;
  m.fault = code;
  // Waits for space, unlike every other send: the caller stops here anyway,
  // and a lost fault report would turn F1/F2/F4 into a later, vaguer F3.
  xQueueSend(sys_q, &m, portMAX_DELAY);
  for (;;) {
    vTaskSuspend(NULL);
  }
}

/**
 * The one latched safe state, for fatal faults (F3, F4). Same steps, same
 * order, for every fatal code: stop sampling and processing (imu_acq, dsp). serial_out and ble_link keep running so the fault
 * still reaches Serial and the app. Called only by supervisor_task, only once.
 * @param ctx  Handles of the tasks to stop.
 * @return None.
 */
static void enter_safe_state(const app_ctx_t *ctx) {
  vTaskSuspend(ctx->imu_acq_task);  // Harmless if it already stopped itself
  vTaskSuspend(ctx->dsp_task);
}

/**
 * The warning level for a new reading. Steps up as soon as the reading is over
 * a threshold, and back down only once it is TEMP_HYST_F below it, so a reading
 * that sits right at a threshold does not make the LEDs flicker. With 100 / 110
 * F and 2 F: up above 100 and 110, down below 108 and 98.
 * @param prev    The current level.
 * @param temp_f  The new reading, F.
 * @return The new level.
 */
static temp_level_t temp_level_next(temp_level_t prev, float temp_f) {
  if (temp_f > TEMP_CRIT_F) {
    return TEMP_CRIT;
  }
  if (prev == TEMP_CRIT && temp_f >= TEMP_CRIT_F - TEMP_HYST_F) {
    return TEMP_CRIT;
  }
  if (temp_f > TEMP_WARN_F) {
    return TEMP_WARN;
  }
  if (prev != TEMP_OK && temp_f >= TEMP_WARN_F - TEMP_HYST_F) {
    return TEMP_WARN;
  }
  return TEMP_OK;
}

void supervisor_task(void *param) {
  const app_ctx_t *ctx = (const app_ctx_t *)param;

  // Latest counters, copied from heartbeats.
  uint32_t samples = 0;
  uint32_t sample_q_drops = 0;
  uint32_t drdy_timeouts = 0;
  uint32_t dsp_out_q_drops = 0;
  uint32_t ble_out_q_drops = 0;
  uint32_t dsp_ble_q_drops = 0;  // Segments dsp could not queue for BLE
  uint32_t inf_ble_q_drops = 0;  // Events the inference task could not queue for BLE
  uint32_t ble_sent = 0;
  uint32_t ble_fails = 0;
  uint32_t serial_drops = 0;
  uint32_t imu_recoveries = 0;
  uint32_t inf_out_q_drops = 0;
  uint32_t inferences = 0;
  uint32_t inf_skips = 0;
  uint32_t lat_last_us = 0;
  uint32_t lat_max_us = 0;
  fault_code_t model_fault = FAULT_NONE;  // F5-F8 from the inference heartbeat
  float imu_temp_c = 0.0f;      // From the imu_acq heartbeat
  bool temp_ok = false;         // imu_temp_c is a reading since the last (re)init
  temp_level_t temp_level = TEMP_OK;  // Level LED1 / LED2 show
  uint32_t own_out_q_drops = 0;  // HLT / FLT / TEMP lines this task could not queue

  status_led_init();  // LEDs off until the first reading

  // Every task gets a full HEARTBEAT_TIMEOUT_MS from now before it counts as
  // missing, which covers IMU and BLE init at boot.
  int64_t last_heard_us[TASK_COUNT];
  const int64_t start_us = esp_timer_get_time();
  for (int i = 0; i < TASK_COUNT; i++) {
    last_heard_us[i] = start_us;
  }

  fault_code_t fault = FAULT_NONE;     // First fatal fault reported wins
  bool safe = false;                   // Latched safe state (fatal faults only)
  fault_code_t imu_down = FAULT_NONE;  // F1/F2 while imu_acq is retrying
  bool imu_up_pending = false;         // IMU-up notice not yet queued for ble_link
  TickType_t last_wake = xTaskGetTickCount();

  for (;;) {
    vTaskDelayUntil(&last_wake, pdMS_TO_TICKS(SUPERVISOR_PERIOD_MS));
    const int64_t now_us = esp_timer_get_time();

    // Drain sys_q without waiting. Keeps draining in the safe state so the
    // remaining senders never see a full queue.
    sys_msg_t m;
    while (xQueueReceive(ctx->sys_q, &m, 0) == pdTRUE) {
      if (m.task >= TASK_COUNT) {
        continue;  // Malformed: ignore rather than index out of range
      }
      if (m.kind == SYS_FAULT) {
        if (fault == FAULT_NONE) {
          fault = m.fault;
        }
        continue;
      }
      if (m.kind == SYS_IMU_DOWN) {
        // Processed in order, so a down and an up in one drain end up "up".
        imu_down = m.fault;
        imu_up_pending = false;
        temp_ok = false;  // The last reading is old: hold the level until a new one
        continue;
      }
      if (m.kind == SYS_IMU_UP) {
        imu_down = FAULT_NONE;
        imu_up_pending = true;
        continue;
      }
      last_heard_us[m.task] = now_us;
      if (m.task == TASK_IMU_ACQ) {
        samples = m.samples;
        sample_q_drops = m.sample_q_drops;
        drdy_timeouts = m.drdy_timeouts;
        imu_recoveries = m.imu_recoveries;
        imu_temp_c = m.imu_temp_c;
        temp_ok = m.temp_ok;
      } else if (m.task == TASK_DSP) {
        dsp_out_q_drops = m.out_q_drops;
        dsp_ble_q_drops = m.ble_q_drops;
      } else if (m.task == TASK_BLE_LINK) {
        ble_out_q_drops = m.out_q_drops;
        ble_sent = m.ble_sent;
        ble_fails = m.ble_fails;
      } else if (m.task == TASK_SERIAL_OUT) {
        serial_drops = m.serial_drops;
      } else if (m.task == TASK_INFERENCE) {
        inf_out_q_drops = m.out_q_drops;
        inf_ble_q_drops = m.ble_q_drops;
        inferences = m.inferences;
        inf_skips = m.inf_skips;
        lat_last_us = m.lat_last_us;
        lat_max_us = m.lat_max_us;
        model_fault = m.fault;
      }
    }

    if (!safe) {
      if (fault == FAULT_NONE) {
        for (int i = 0; i < TASK_COUNT; i++) {
          if (now_us - last_heard_us[i] >= (int64_t)HEARTBEAT_TIMEOUT_MS * 1000) {
            fault = FAULT_HEARTBEAT;
            break;
          }
        }
      }
      if (fault != FAULT_NONE) {
        enter_safe_state(ctx);
        safe = true;
      }
    }

    out_msg_t out = {};
    if (!safe && imu_down == FAULT_NONE) {
      if (imu_up_pending) {
        // Once, to the front, zero wait. If ble_q is full, try again next
        // second, so the app is never left showing imu_ok:false.
        ble_msg_t up = {};
        up.tag = BLE_IMU_UP;
        if (xQueueSendToFront(ctx->ble_q, &up, 0) == pdTRUE) {
          imu_up_pending = false;
        }
      }
      out.tag = OUT_HLT;
      out.hlt.t_ms = (uint32_t)(now_us / 1000);
      out.hlt.samples = samples;
      out.hlt.sample_q_drops = sample_q_drops;
      out.hlt.out_q_drops = dsp_out_q_drops + ble_out_q_drops + inf_out_q_drops +
                            own_out_q_drops;
      out.hlt.drdy_timeouts = drdy_timeouts;
      out.hlt.ble_q_drops = dsp_ble_q_drops + inf_ble_q_drops;
      out.hlt.ble_sent = ble_sent;
      out.hlt.ble_fails = ble_fails;
      out.hlt.serial_drops = serial_drops;
      out.hlt.imu_recoveries = imu_recoveries;
      out.hlt.inferences = inferences;
      out.hlt.inf_skips = inf_skips;
      out.hlt.lat_last_us = lat_last_us;
      out.hlt.lat_max_us = lat_max_us;
    } else {
      out.tag = OUT_FLT;
      out.flt.code = safe ? fault : imu_down;  // A fatal fault outranks F1/F2

      // Repeated every second and harmless to repeat: ble_link only acts on
      // the first of each outage. To the front of the queue, zero wait, so a
      // full queue or a stopped ble_link (F3, F4) never blocks this task.
      ble_msg_t down = {};
      down.tag = BLE_IMU_DOWN;
      xQueueSendToFront(ctx->ble_q, &down, 0);
    }
    if (xQueueSend(ctx->out_q, &out, 0) != pdTRUE) {
      own_out_q_drops++;
    }
    // IMU temperature warning, only with a reading taken since the IMU was last
    // (re)initialized. While the IMU is down or in the safe state no new
    // reading comes, so the LEDs keep their last level and no TEMP goes out.
    if (out.tag == OUT_HLT && temp_ok) {
      const float temp_f = imu_temp_c * 1.8f + 32.0f;
      temp_level = temp_level_next(temp_level, temp_f);
      status_led_set(temp_level);
      out_msg_t tm = {};
      tm.tag = OUT_TEMP;
      tm.temp.t_ms = out.hlt.t_ms;
      tm.temp.temp_c = imu_temp_c;
      tm.temp.temp_f = temp_f;
      tm.temp.level = temp_level;
      if (xQueueSend(ctx->out_q, &tm, 0) != pdTRUE) {
        own_out_q_drops++;
      }
    }
    // A model fault stops inference only: streaming goes on, so HLT went out
    // above, and the fault follows it every second (owner, 2026-11-24).
    if (out.tag == OUT_HLT && model_fault != FAULT_NONE) {
      out_msg_t mf = {};
      mf.tag = OUT_FLT;
      mf.flt.code = model_fault;
      if (xQueueSend(ctx->out_q, &mf, 0) != pdTRUE) {
        own_out_q_drops++;
      }
    }
  }
}
