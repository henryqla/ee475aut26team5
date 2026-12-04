/*
 * File:        status_led.cpp
 * Authors:     Henry (owner); first draft written with Claude
 * Date:        2026-12-04
 * Version:     0.2.1-bench
 * Change:      0.2.1-bench (IMU temperature warning; owner approved the plan,
 *              2026-12-04): new file.
 * Description: LED1 and LED2 for the IMU temperature warning. One periodic
 *              esp_timer (every LED_BLINK_HALF_MS, in the esp_timer task on
 *              core 0) flips a shared on/off phase and writes both LEDs from the
 *              level the supervisor last set, so the two always blink in step.
 *              No task of its own, so no heartbeat; each tick costs a few
 *              microseconds and never touches core 1 (imu_acq, dsp, inference).
 *              Compiled to empty functions on a board without LEDs
 *              (STATUS_LED_PRESENT 0).
 */

// ============================================================================
// Includes
// ============================================================================

#include <atomic>
#include "esp_timer.h"
#include "board_pins.h"
#include "config.h"
#include "types.h"
#include "status_led.h"

#if STATUS_LED_PRESENT

// ============================================================================
// Macros
// ============================================================================

// GPIO level that lights an LED (LED_ACTIVE_HIGH in board_pins.h).
#if !defined(LED_ACTIVE_HIGH)
#error "board_pins.h: a board with PIN_LED1 / PIN_LED2 must define LED_ACTIVE_HIGH (1 or 0)"
#elif LED_ACTIVE_HIGH
#define LED_ON   HIGH
#define LED_OFF  LOW
#else
#define LED_ON   LOW
#define LED_OFF  HIGH
#endif

// ============================================================================
// Globals
// ============================================================================

// Written by supervisor_task, read by the timer callback. Atomic, so neither
// side ever waits.
static std::atomic<uint8_t> s_level{TEMP_OK};

// On half of the blink cycle. Only the timer callback touches it.
static bool s_phase = false;

static esp_timer_handle_t s_timer = NULL;

// ============================================================================
// Prototypes
// ============================================================================

static void led_write(int pin, bool on);
static void blink_tick(void *arg);

// ============================================================================
// Implementations
// ============================================================================

/**
 * @param pin  PIN_LED1 or PIN_LED2.
 * @param on   true to light it.
 * @return None.
 */
static void led_write(int pin, bool on) {
  digitalWrite(pin, on ? LED_ON : LED_OFF);
}

/**
 * Timer callback, every LED_BLINK_HALF_MS: flips the phase and writes both
 * LEDs. Below the warning level an LED is written off on every tick, so a
 * level that drops always leaves it dark.
 * @param arg  Unused.
 * @return None.
 */
static void blink_tick(void *arg) {
  (void)arg;
  s_phase = !s_phase;
  const uint8_t level = s_level.load(std::memory_order_relaxed);
  led_write(PIN_LED1, s_phase && level >= TEMP_WARN);
  led_write(PIN_LED2, s_phase && level >= TEMP_CRIT);
}

void status_led_init(void) {
  pinMode(PIN_LED1, OUTPUT);
  pinMode(PIN_LED2, OUTPUT);
  led_write(PIN_LED1, false);
  led_write(PIN_LED2, false);

  esp_timer_create_args_t args = {};
  args.callback = blink_tick;
  args.arg = NULL;
  args.dispatch_method = ESP_TIMER_TASK;
  args.name = "status_led";
  if (esp_timer_create(&args, &s_timer) != ESP_OK) {
    s_timer = NULL;
    return;  // Heap exhausted at boot: LEDs stay off, the TEMP line still shows the level
  }
  if (esp_timer_start_periodic(s_timer, (uint64_t)LED_BLINK_HALF_MS * 1000) != ESP_OK) {
    esp_timer_delete(s_timer);
    s_timer = NULL;
  }
}

void status_led_set(temp_level_t level) {
  s_level.store((uint8_t)level, std::memory_order_relaxed);
}

#else  // STATUS_LED_PRESENT

// No LEDs on this board (bench DevKit): the warning shows only in TEMP lines.

void status_led_init(void) {}

void status_led_set(temp_level_t level) {
  (void)level;
}

#endif  // STATUS_LED_PRESENT
