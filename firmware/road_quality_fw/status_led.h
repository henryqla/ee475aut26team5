/*
 * File:        status_led.h
 * Authors:     Henry (owner); first draft written with Claude
 * Date:        2026-12-04
 * Version:     0.2.1-bench
 * Change:      0.2.1-bench (IMU temperature warning; owner approved the plan,
 *              2026-12-04): new file.
 * Description: LED1 and LED2: the IMU temperature warning. The supervisor sets
 *              the level once a second; an esp_timer blinks the LEDs for it
 *              (TEMP_OK: both off; TEMP_WARN: LED1 blinks; TEMP_CRIT: LED1 and
 *              LED2 blink together, at 1000 / (2 x LED_BLINK_HALF_MS) Hz). On a
 *              board without LEDs (no PIN_LED1 / PIN_LED2 in board_pins.h, as on
 *              the bench DevKit) both calls do nothing.
 */

#ifndef STATUS_LED_H
#define STATUS_LED_H

// ============================================================================
// Includes
// ============================================================================

#include "board_pins.h"
#include "types.h"

// ============================================================================
// Macros
// ============================================================================

// 1 if this build drives LED1 and LED2 (PCB), 0 if the board has none (bench).
// Printed in BOOT and CFG as leds=.
#if defined(PIN_LED1) && defined(PIN_LED2)
#define STATUS_LED_PRESENT  1
#else
#define STATUS_LED_PRESENT  0
#endif

// ============================================================================
// Prototypes
// ============================================================================

/**
 * Makes LED1 and LED2 outputs, turns them off, and starts the blink timer
 * (every LED_BLINK_HALF_MS, in the esp_timer task on core 0). Called once, by
 * supervisor_task before its loop. If the timer cannot be created (only when
 * the heap is exhausted at boot) the LEDs stay off and nothing else changes:
 * the TEMP line still carries the level.
 * @return None.
 */
void status_led_init(void);

/**
 * Sets the warning level the LEDs show from the next blink tick on. Never
 * waits. Called by supervisor_task.
 * @param level  TEMP_OK, TEMP_WARN or TEMP_CRIT.
 * @return None.
 */
void status_led_set(temp_level_t level);

#endif  // STATUS_LED_H
