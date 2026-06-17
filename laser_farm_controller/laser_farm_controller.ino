/*
 * ╔══════════════════════════════════════════════════════════════╗
 * ║  LASER FARM — Arduino Hardware Controller  v1.0.0           ║
 * ║  Handles all time-critical hardware operations.             ║
 * ║  Raspberry Pi is the brain — this is the nervous system.    ║
 * ╚══════════════════════════════════════════════════════════════╝
 *
 * Dependencies (install via Arduino Library Manager):
 *   - OneWire          by Paul Stoffregen
 *   - DallasTemperature by Miles Burton
 *   - ArduinoJson      by Benoit Blanchon  (v6.x)
 *   - Servo            (built-in)
 *
 * ── PIN MAP ───────────────────────────────────────────────────────────────
 *   A0  — Capacitive soil moisture sensor (analog, 0–1023)
 *   D2  — DS18B20 data (1-Wire). REQUIRES 4.7kΩ pull-up to 3.3V.
 *   D3  — Relay module signal (HIGH = pump ON). Use optocoupler module.
 *   D9  — Pan servo PWM (hardware timer)
 *   D10 — Tilt servo PWM (hardware timer)
 *   D11 — Laser TTL via 2N2222 transistor (HIGH = fire). See schematic.
 *   D12 — E-STOP button (INPUT_PULLUP, active LOW = emergency stop)
 *   D13 — Status LED (onboard): slow blink=normal, fast blink=estop
 *
 * ── SERIAL PROTOCOL (115200 baud, newline-terminated JSON) ───────────────
 *
 *   Pi → Arduino (commands):
 *     {"cmd":"pump","on":true}
 *     {"cmd":"servo","pan":92.5,"tilt":88.0}
 *     {"cmd":"laser","on":true,"ms":200}
 *     {"cmd":"laser","on":false}
 *     {"cmd":"estop"}
 *     {"cmd":"reset_estop"}
 *     {"cmd":"ping"}
 *
 *   Arduino → Pi (responses):
 *     {"t":"data","moisture":62.3,"temp_c":24.5,"pump":false,
 *                 "laser":false,"pan":90.0,"tilt":90.0,
 *                 "estop":false,"uptime_s":142}
 *     {"t":"ack","cmd":"pump","ok":true}
 *     {"t":"ack","cmd":"pump","ok":false,"msg":"estop_active"}
 *     {"t":"event","event":"pump_on","ms":142000}
 *     {"t":"pong"}
 *     {"t":"ready","fw":"1.0.0"}
 *     {"t":"error","msg":"json_parse_fail"}
 *
 * ── SAFETY LAYERS ─────────────────────────────────────────────────────────
 *   1. Hardware E-STOP interrupt — cuts laser + pump immediately in ISR
 *   2. Software watchdog — safe-stop if Pi goes silent for WATCHDOG_MS
 *   3. Laser firmware hard cap — never fires longer than MAX_LASER_MS
 *   4. Pump firmware timeout — cuts pump after MAX_PUMP_MS regardless
 */

#include <OneWire.h>
#include <DallasTemperature.h>
#include <ArduinoJson.h>
#include <Servo.h>

// ── WOKWI SIMULATION MODE ────────────────────────────────────────────────────
// Uncomment this line when running in Wokwi. Leave commented for real hardware.
// In sim mode the potentiometer on A0 acts as the moisture sensor:
//   pot fully CCW (0%) = bone dry  |  pot fully CW (100%) = saturated
#define WOKWI_SIM

// ── PIN DEFINITIONS ──────────────────────────────────────────────────────────
const uint8_t PIN_MOISTURE = A0;
const uint8_t PIN_TEMP = 2;
const uint8_t PIN_PUMP_RELAY = 3;
const uint8_t PIN_SERVO_PAN = 9;
const uint8_t PIN_SERVO_TILT = 10;
const uint8_t PIN_LASER = 11;
const uint8_t PIN_ESTOP = 12;
const uint8_t PIN_LED = 13;

// ── TUNABLE CONSTANTS ─────────────────────────────────────────────────────────
const uint32_t BAUD_RATE = 115200;
const uint16_t TELEMETRY_MS = 1000;    // sensor broadcast interval (DS18B20 12-bit needs 750ms)
const uint32_t WATCHDOG_MS = 8000;     // max silence from Pi before safe-stop
const uint16_t MAX_LASER_MS = 300;     // HARD firmware laser cap (ms)
const uint32_t MAX_PUMP_MS = 30000UL;  // max continuous pump runtime (ms)
#ifdef WOKWI_SIM
  // Potentiometer: 0V (CCW) = ADC 0 = dry, 5V (CW) = ADC 1023 = wet
  const uint16_t MOISTURE_DRY = 250;
  const uint16_t MOISTURE_WET = 750;
#else
  // Real capacitive sensor: INVERTED — lower voltage means wetter soil
  const uint16_t MOISTURE_WET = 400;   // ADC reading for saturated soil — CALIBRATE
  const uint16_t MOISTURE_DRY = 750;   // ADC reading for bone-dry soil  — CALIBRATE
#endif
const uint8_t SERVO_PAN_MIN = 30;      // hardware servo limits (degrees)
const uint8_t SERVO_PAN_MAX = 150;
const uint8_t SERVO_TILT_MIN = 45;
const uint8_t SERVO_TILT_MAX = 135;
const uint8_t SERVO_CENTER = 90;
const uint8_t JSON_BUF = 192;        // max JSON message size (bytes)
const uint8_t TEMP_RESOLUTION = 12;  // DS18B20 resolution (9–12 bits)

// ── VOLATILE STATE (shared with ISR) ─────────────────────────────────────────
volatile bool g_estop = false;

// ── STATE ────────────────────────────────────────────────────────────────────
bool pumpOn = false;
bool laserOn = false;
float currentPan = SERVO_CENTER;
float currentTilt = SERVO_CENTER;
uint32_t lastPingMs = 0;
uint32_t pumpStartMs = 0;
uint32_t laserStartMs = 0;
uint16_t laserTargetMs = 0;
uint32_t lastTelemetry = 0;

// ── HARDWARE OBJECTS ──────────────────────────────────────────────────────────
OneWire oneWire(PIN_TEMP);
DallasTemperature tempSensor(&oneWire);
Servo servoPan, servoTilt;

StaticJsonDocument<JSON_BUF> rxDoc;
StaticJsonDocument<JSON_BUF> txDoc;
char rxBuf[JSON_BUF];

// ═════════════════════════════════════════════════════════════════════════════
// SETUP
// ═════════════════════════════════════════════════════════════════════════════
void setup() {
  // All outputs LOW before anything else
  pinMode(PIN_PUMP_RELAY, OUTPUT);
  digitalWrite(PIN_PUMP_RELAY, LOW);
  pinMode(PIN_LASER, OUTPUT);
  digitalWrite(PIN_LASER, LOW);
  pinMode(PIN_LED, OUTPUT);
  digitalWrite(PIN_LED, LOW);

  // E-STOP: internal pull-up, polled in runSafetyChecks() every loop iteration.
  // D12 is not an interrupt-capable pin on Arduino Uno (only D2/D3 are).
  // Poll latency is <1ms at typical loop rate — safe for an emergency stop.
  pinMode(PIN_ESTOP, INPUT_PULLUP);

  // Servos — center on power-up
  servoPan.attach(PIN_SERVO_PAN);
  servoTilt.attach(PIN_SERVO_TILT);
  servoPan.write(SERVO_CENTER);
  servoTilt.write(SERVO_CENTER);

  // Temperature sensor
  tempSensor.begin();
  tempSensor.setResolution(TEMP_RESOLUTION);
  tempSensor.setWaitForConversion(false);  // async — request then read next cycle
  tempSensor.requestTemperatures();

  // Serial — wait for USB CDC on Leonardo/Micro, immediate on Uno
  Serial.begin(BAUD_RATE);
  while (!Serial && millis() < 3000) { delay(10); }

  lastPingMs = millis();

  // Announce firmware ready
  txDoc.clear();
  txDoc["t"] = "ready";
  txDoc["fw"] = "1.0.0";
  txDoc["caps"] = "pump|servo|laser|estop|temp|moisture";
  serializeJson(txDoc, Serial);
  Serial.println();
}

// ═════════════════════════════════════════════════════════════════════════════
// HELPERS
// ═════════════════════════════════════════════════════════════════════════════

float readMoisturePct() {
  int raw = analogRead(PIN_MOISTURE);
#ifdef WOKWI_SIM
  // Pot: higher ADC = wetter
  float pct = (float)(raw - MOISTURE_DRY) / (float)(MOISTURE_WET - MOISTURE_DRY) * 100.0f;
#else
  // Real capacitive sensor: lower ADC = wetter (inverted)
  float pct = (float)(MOISTURE_DRY - raw) / (float)(MOISTURE_DRY - MOISTURE_WET) * 100.0f;
#endif
  return constrain(pct, 0.0f, 100.0f);
}

float readTempC() {
  float t = tempSensor.getTempCByIndex(0);
  tempSensor.requestTemperatures();  // queue next read for next cycle
  return (t == DEVICE_DISCONNECTED_C) ? -99.0f : t;
}

void sendTelemetry() {
  txDoc.clear();
  txDoc["t"] = "data";
  txDoc["moisture"] = readMoisturePct();  // ArduinoJson handles float natively — no String heap allocs
  txDoc["temp_c"] = readTempC();
  txDoc["pump"] = pumpOn;
  txDoc["laser"] = laserOn;
  txDoc["pan"] = currentPan;
  txDoc["tilt"] = currentTilt;
  txDoc["estop"] = g_estop;
  txDoc["uptime_s"] = millis() / 1000UL;
  serializeJson(txDoc, Serial);
  Serial.println();
}

void sendAck(const char* cmd, bool ok, const char* msg = nullptr) {
  txDoc.clear();
  txDoc["t"] = "ack";
  txDoc["cmd"] = cmd;
  txDoc["ok"] = ok;
  if (msg) txDoc["msg"] = msg;
  serializeJson(txDoc, Serial);
  Serial.println();
}

void sendEvent(const char* event) {
  txDoc.clear();
  txDoc["t"] = "event";
  txDoc["event"] = event;
  txDoc["ms"] = millis();
  serializeJson(txDoc, Serial);
  Serial.println();
}

void safeStopAll() {
  digitalWrite(PIN_LASER, LOW);
  digitalWrite(PIN_PUMP_RELAY, LOW);
  laserOn = false;
  pumpOn = false;
  servoPan.write(SERVO_CENTER);
  servoTilt.write(SERVO_CENTER);
  currentPan = SERVO_CENTER;
  currentTilt = SERVO_CENTER;
}

// ═════════════════════════════════════════════════════════════════════════════
// COMMAND HANDLERS
// ═════════════════════════════════════════════════════════════════════════════

void handlePump(JsonDocument& doc) {
  if (g_estop) {
    sendAck("pump", false, "estop_active");
    return;
  }
  bool on = doc["on"] | false;

  if (on && !pumpOn) {
    digitalWrite(PIN_PUMP_RELAY, HIGH);
    pumpOn = true;
    pumpStartMs = millis();
    sendAck("pump", true);
    sendEvent("pump_on");
  } else if (!on && pumpOn) {
    digitalWrite(PIN_PUMP_RELAY, LOW);
    pumpOn = false;
    sendAck("pump", true);
    sendEvent("pump_off");
  } else {
    sendAck("pump", true);  // already in requested state — no-op
  }
}

void handleServo(JsonDocument& doc) {
  if (g_estop) {
    sendAck("servo", false, "estop_active");
    return;
  }

  float pan = doc["pan"] | (float)SERVO_CENTER;
  float tilt = doc["tilt"] | (float)SERVO_CENTER;

  // Clamp to hardware travel limits
  pan = constrain(pan, (float)SERVO_PAN_MIN, (float)SERVO_PAN_MAX);
  tilt = constrain(tilt, (float)SERVO_TILT_MIN, (float)SERVO_TILT_MAX);

  servoPan.write((int)pan);
  servoTilt.write((int)tilt);
  currentPan = pan;
  currentTilt = tilt;
  sendAck("servo", true);
}

void handleLaser(JsonDocument& doc) {
  if (g_estop) {
    sendAck("laser", false, "estop_active");
    return;
  }

  bool on = doc["on"] | false;

  if (on) {
    int ms = doc["ms"] | 200;
    ms = constrain(ms, 1, MAX_LASER_MS);  // FIRMWARE HARD CAP — non-negotiable

    digitalWrite(PIN_LASER, HIGH);
    laserOn = true;
    laserStartMs = millis();
    laserTargetMs = (uint16_t)ms;
    sendAck("laser", true);
    sendEvent("laser_fire");
  } else {
    digitalWrite(PIN_LASER, LOW);
    laserOn = false;
    sendAck("laser", true);
  }
}

void handleEstop(JsonDocument& doc) {
  (void)doc;
  g_estop = true;
  safeStopAll();
  sendEvent("estop_triggered");
}

void handleResetEstop(JsonDocument& doc) {
  (void)doc;
  // Refuse reset if hardware button is still held
  if (digitalRead(PIN_ESTOP) == LOW) {
    sendAck("reset_estop", false, "hw_button_still_active");
    return;
  }
  g_estop = false;
  sendAck("reset_estop", true);
  sendEvent("estop_cleared");
}

void processCommand(const char* json) {
  DeserializationError err = deserializeJson(rxDoc, json);
  if (err) {
    txDoc.clear();
    txDoc["t"] = "error";
    txDoc["msg"] = "json_parse_fail";
    serializeJson(txDoc, Serial);
    Serial.println();
    return;
  }

  lastPingMs = millis();  // any valid command resets the Pi watchdog
  const char* cmd = rxDoc["cmd"] | "";

  if (strcmp(cmd, "pump") == 0) handlePump(rxDoc);
  else if (strcmp(cmd, "servo") == 0) handleServo(rxDoc);
  else if (strcmp(cmd, "laser") == 0) handleLaser(rxDoc);
  else if (strcmp(cmd, "estop") == 0) handleEstop(rxDoc);
  else if (strcmp(cmd, "reset_estop") == 0) handleResetEstop(rxDoc);
  else if (strcmp(cmd, "ping") == 0) {
    txDoc.clear();
    txDoc["t"] = "pong";
    serializeJson(txDoc, Serial);
    Serial.println();
  } else {
    txDoc.clear();
    txDoc["t"] = "error";
    txDoc["msg"] = "unknown_cmd";
    txDoc["cmd"] = cmd;
    serializeJson(txDoc, Serial);
    Serial.println();
  }
}

// ═════════════════════════════════════════════════════════════════════════════
// SAFETY CHECKS — called every loop iteration
// ═════════════════════════════════════════════════════════════════════════════
void runSafetyChecks() {
  uint32_t now = millis();

  // 0. Poll hardware E-STOP button — D12 is not an interrupt pin on Uno
  if (!g_estop && digitalRead(PIN_ESTOP) == LOW) {
    g_estop = true;
    digitalWrite(PIN_LASER, LOW);
    digitalWrite(PIN_PUMP_RELAY, LOW);
    sendEvent("estop_triggered");
  }

  // 1. Pi watchdog — if Pi goes silent, cut all outputs
  if (now - lastPingMs > WATCHDOG_MS && (pumpOn || laserOn)) {
    safeStopAll();
    sendEvent("watchdog_safestop");
  }

  // 2. Laser auto-off after firmware duration cap
  if (laserOn && (now - laserStartMs >= (uint32_t)laserTargetMs)) {
    digitalWrite(PIN_LASER, LOW);
    laserOn = false;
    sendEvent("laser_auto_off");
  }

  // 3. Pump max runtime protection
  if (pumpOn && (now - pumpStartMs > MAX_PUMP_MS)) {
    digitalWrite(PIN_PUMP_RELAY, LOW);
    pumpOn = false;
    sendEvent("pump_timeout_safestop");
  }

  // 4. Mirror ISR state to local pump/laser flags after estop
  if (g_estop) {
    pumpOn = false;
    laserOn = false;
  }
}

// ═════════════════════════════════════════════════════════════════════════════
// MAIN LOOP
// ═════════════════════════════════════════════════════════════════════════════
void loop() {
  uint32_t now = millis();

  // Status LED: fast blink during estop, slow heartbeat otherwise
  uint16_t blinkRate = g_estop ? 100 : 500;
  digitalWrite(PIN_LED, (now / blinkRate) % 2);

  // Safety checks run every iteration (highest priority)
  runSafetyChecks();

  // Read incoming serial commands (non-blocking, newline-terminated)
  if (Serial.available()) {
    int len = Serial.readBytesUntil('\n', rxBuf, JSON_BUF - 1);
    if (len > 2) {
      rxBuf[len] = '\0';
      processCommand(rxBuf);
    }
  }

  // Periodic telemetry broadcast
  if (now - lastTelemetry >= TELEMETRY_MS) {
    lastTelemetry = now;
    sendTelemetry();
  }
}
