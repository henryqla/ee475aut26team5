/*
 * File:        imu_readout.ino
 * Description: LSM6DSO32X IMU SPI readout with GPIO 16 LED blink
 *              and system uptime display
 */

// ============================================================================
// Includes
// ============================================================================

#include <SPI.h>
#include <Adafruit_LSM6DSO32.h>

// ============================================================================
// Macros
// ============================================================================

#define SKETCH_VERSION "0.1.2-draft"

// SPI pins
#define PIN_SPI_SCK 14
#define PIN_SPI_MISO 12
#define PIN_SPI_MOSI 13
#define PIN_IMU_CS 21

// LED
#define PIN_LED 16
#define LED_BLINK_MS 500

// IMU settings
#define SPI_CLOCK_HZ 1000000
#define IMU_ACCEL_RATE LSM6DS_RATE_416_HZ
#define IMU_GYRO_RATE LSM6DS_RATE_416_HZ
#define IMU_ACCEL_RANGE LSM6DSO32_ACCEL_RANGE_8_G
#define IMU_GYRO_RANGE LSM6DS_GYRO_RANGE_500_DPS

// WHO_AM_I
#define IMU_WHO_AM_I 0x6C

// Serial and timing
#define SERIAL_BAUD 115200
#define SERIAL_WAIT_MS 2000
#define PRINT_PERIOD_MS 1000

// ============================================================================
// Globals
// ============================================================================

class ImuDevice : public Adafruit_LSM6DSO32 {
public:
  uint8_t who_am_i(void) {
    return chipID();
  }
};

static ImuDevice s_imu;

static char s_error[96] = "";

static uint32_t s_last_print_ms = 0;

// LED timing
static uint32_t s_last_led_toggle_ms = 0;
static bool s_led_state = false;

// ============================================================================
// Prototypes
// ============================================================================

static void set_who_am_i_error(const char *what, uint8_t id);
static bool imu_init(void);
static void print_sample(void);
static void print_uptime(uint32_t uptime_ms);

// ============================================================================
// Implementations
// ============================================================================

static void set_who_am_i_error(const char *what, uint8_t id) {
  const bool no_answer = (id == 0x00 || id == 0xFF);

  snprintf(s_error, sizeof(s_error),
           "%s: WHO_AM_I=0x%02X, expected 0x%02X (%s)",
           what, id, IMU_WHO_AM_I,
           no_answer ? "no answer: check power, CS, MISO"
                     : "corrupt or wrong part");
}

// ----------------------------------------------------------------------------
// IMU Initialization
// ----------------------------------------------------------------------------

static bool imu_init(void) {

  if (!SPI.begin(PIN_SPI_SCK, PIN_SPI_MISO,
                 PIN_SPI_MOSI, PIN_IMU_CS)) {
    snprintf(s_error, sizeof(s_error), "SPI.begin() failed");
    return false;
  }

  if (!s_imu.begin_SPI(PIN_IMU_CS, &SPI, 0, SPI_CLOCK_HZ)) {
    set_who_am_i_error("IMU not found", s_imu.who_am_i());
    return false;
  }

  s_imu.setAccelRange(IMU_ACCEL_RANGE);
  s_imu.setGyroRange(IMU_GYRO_RANGE);
  s_imu.setAccelDataRate(IMU_ACCEL_RATE);
  s_imu.setGyroDataRate(IMU_GYRO_RATE);

  if (s_imu.getAccelRange() != IMU_ACCEL_RANGE ||
      s_imu.getGyroRange() != IMU_GYRO_RANGE ||
      s_imu.getAccelDataRate() != IMU_ACCEL_RATE ||
      s_imu.getGyroDataRate() != IMU_GYRO_RATE) {

    snprintf(s_error, sizeof(s_error),
             "IMU settings did not read back: writes not landing (check MOSI)");
    return false;
  }

  return true;
}

// ----------------------------------------------------------------------------
// Uptime Display
// ----------------------------------------------------------------------------

static void print_uptime(uint32_t uptime_ms) {

  uint32_t total_seconds = uptime_ms / 1000;

  uint32_t hours = total_seconds / 3600;
  uint32_t minutes = (total_seconds % 3600) / 60;
  uint32_t seconds = total_seconds % 60;

  Serial.printf(" | Uptime: %02lu:%02lu:%02lu",
                (unsigned long)hours,
                (unsigned long)minutes,
                (unsigned long)seconds);
}

// ----------------------------------------------------------------------------
// IMU Sample Output
// ----------------------------------------------------------------------------

static void print_sample(void) {

  sensors_event_t accel, gyro, temp;
  s_imu.getEvent(&accel, &gyro, &temp);

  Serial.println();
  Serial.println("-------------------- IMU SAMPLE --------------------");

  Serial.printf("Acceleration [g]   X: %+7.3f  Y: %+7.3f  Z: %+7.3f\n",
                accel.acceleration.x / SENSORS_GRAVITY_STANDARD,
                accel.acceleration.y / SENSORS_GRAVITY_STANDARD,
                accel.acceleration.z / SENSORS_GRAVITY_STANDARD);

  Serial.printf("Gyroscope [dps]    X: %+7.2f  Y: %+7.2f  Z: %+7.2f\n",
                gyro.gyro.x * SENSORS_RADS_TO_DPS,
                gyro.gyro.y * SENSORS_RADS_TO_DPS,
                gyro.gyro.z * SENSORS_RADS_TO_DPS);

  float temp_c = temp.temperature;
  float temp_f = (temp_c * 1.8) + 32.0;

  // Temperature and uptime on the same line
  Serial.printf("Temperature       %6.2f C | %6.2f F",
                temp_c, temp_f);

  print_uptime(millis());

  Serial.println();
  Serial.println("-----------------------------------------------------");
}

// ============================================================================
// Setup
// ============================================================================

void setup() {

  // Initialize LED
  pinMode(PIN_LED, OUTPUT);
  digitalWrite(PIN_LED, LOW);

  Serial.begin(SERIAL_BAUD);

  // Wait for Serial monitor, but do not block indefinitely
  const uint32_t wait_start_ms = millis();

  while (!Serial && (millis() - wait_start_ms < SERIAL_WAIT_MS)) {
  }

  Serial.println();
  Serial.println("=====================================================");
  Serial.println("       LSM6DSO32X IMU READOUT  |  " SKETCH_VERSION);
  Serial.println(" SPI: 1 MHz | ODR: 416 Hz | Accel: +/-8 g | Gyro: +/-500 dps");
  Serial.println(" LED: GPIO 16 | Blink: 500 ms");
  Serial.println("=====================================================");

  imu_init();

  s_last_print_ms = millis();
  s_last_led_toggle_ms = millis();
}

// ============================================================================
// Main Loop
// ============================================================================

void loop() {

  // --------------------------------------------------------------------------
  // LED blink (non-blocking)
  // --------------------------------------------------------------------------

  if (millis() - s_last_led_toggle_ms >= LED_BLINK_MS) {

    s_last_led_toggle_ms = millis();

    s_led_state = !s_led_state;
    digitalWrite(PIN_LED, s_led_state);
  }

  // --------------------------------------------------------------------------
  // IMU sampling and serial output
  // --------------------------------------------------------------------------

  if (millis() - s_last_print_ms < PRINT_PERIOD_MS) {
    return;
  }

  s_last_print_ms += PRINT_PERIOD_MS;

  // Check whether the IMU is still responding
  if (s_error[0] == '\0') {

    const uint8_t id = s_imu.who_am_i();

    if (id != IMU_WHO_AM_I) {
      set_who_am_i_error("IMU lost", id);
    }
  }

  // Print either the error or the IMU sample
  if (s_error[0] != '\0') {

    Serial.printf("\n[IMU ERROR] %s\n", s_error);

  } else {

    print_sample();
  }
}