#pragma once

#include <Arduino.h>
#include <Wire.h>
#include <driver/adc.h>
#include <driver/ledc.h>
#include <driver/rtc_io.h>
#include <esp_adc_cal.h>
#include "BoardConfig.h"
#include "ManualValveConfig.h"
#include "PumpTach.h"

namespace basu {

enum class SensorReadState { Never, Reading, OutOfRange, Unavailable };
enum class SensorTestScope { IdleOnly, IdleOrManualValves };

struct SensorTestMillivolts {
  uint32_t pressure = 0;
  uint32_t flow = 0;
  uint32_t pumpFeedback = 0;
};

struct PumpPwmReadback {
  int pin;
  uint32_t frequencyHz;
  uint32_t dutyCode;
  int resolutionBits;
};

inline const char* analogSourceName(AnalogSource source) {
  switch (source) {
    case AnalogSource::NativeAdc1: return "native_adc1";
    case AnalogSource::NativeAdc2: return "native_adc2";
    case AnalogSource::Ads1115: return "ads1115";
    default: return "disabled";
  }
}

// Diagnostics describe configured acquisition, not electrical connectivity.
// The classifier is read-only and cannot initialize a sensor or unlock outputs.
inline const char* classifySensorStatus(const BoardConfig& board, const AnalogConfig& input,
    const Reading& reading, SensorReadState acquisition, bool profileValidated, bool hardwareReady,
    bool simulation, uint32_t now) {
  if (simulation) return "simulated";
  if (input.source == AnalogSource::Disabled) return "not_configured";
  if (!board.verifiedBoardConfig || !board.safeProfileVerified) return "profile_locked";
  if (!calibrationValid(board, input)) return "uncalibrated";
  if (!profileValidated) return "profile_locked";
  if (!hardwareReady || acquisition == SensorReadState::Unavailable) return "hardware_unavailable";
  if (acquisition == SensorReadState::Never) return "stale";
  if (acquisition == SensorReadState::OutOfRange || !reading.valid) return "out_of_range";
  return reading.fresh(now, board.sensorMaxAgeMs) ? "reading_received" : "stale";
}

// Simulation never accesses I/O. Full pump/sensor I/O requires BoardConfig;
// the independent confirmed manual mapping initializes only the 595 relay pins.
class Hardware {
 public:
  Hardware(BoardConfig config, bool simulation)
      : config_(config), simulation_(simulation), pumpTach_(config.pumpTachPin, config.pumpTachPulsesPerRevolution) {}

  bool begin() {
    if (simulation_) return true;
    const auto& pressure = config_.pressure;
    if (config_.verifiedBoardConfig && !pressure.calibrationVerified && pressure.source == AnalogSource::Ads1115) {
      beginAdsMonitoring();
      return false;
    }
    if (config_.verifiedBoardConfig && !pressure.calibrationVerified && pressure.nativeAdc2Pulldown &&
        pressure.source == AnalogSource::NativeAdc2 && (pressure.pin == 26 || pressure.pin == 27)) {
      error_ = initializeNativeInput(pressure);
      if (!error_) {
        sensorMonitoringOnly_ = true;
        // The optional ADC1 flow input can be sampled with the pump locked.
        // Restrict this to exposed input-only pins, apart from the pressure pin.
        const auto& flow = config_.flow;
        if (flow.source == AnalogSource::NativeAdc1 && flow.pin >= 34 && flow.pin <= 39)
          monitoringFlowReady_ = !initializeNativeInput(flow);
        error_ = "pressure_calibration_pending";
      }
      return false;
    }
    if (const char* error = validateBoardConfig(config_)) { error_ = error; return false; }
    profileValidated_ = true;
    // Set a GPIO contact to STOP first. A shared relay bit is latched LOW
    // with the initial valve word while the shift-register outputs are disabled.
    if (config_.pumpContactBit == -1) {
      setPumpContact(false);
      pinMode(config_.pumpContactPin, OUTPUT);
    }
    ioInitialized_ = true;
    if (config_.relayKind == RelayKind::ShiftRegister595) {
      setOe(false);
      pinMode(config_.shiftOePin, OUTPUT);
      for (int pin : {config_.shiftDataPin, config_.shiftClockPin, config_.shiftLatchPin}) {
        digitalWrite(pin, LOW);
        pinMode(pin, OUTPUT);
      }
    } else {
      for (std::size_t i = 0; i < kValveCount; ++i) {
        digitalWrite(config_.valvePins[i], config_.safeValves[i] == config_.valveActiveHigh[i]);
        pinMode(config_.valvePins[i], OUTPUT);
      }
    }
    writeValves(safeOutputs());
    if (config_.pumpCommandSource == PumpCommandSource::PwmConverter && !beginPumpPwm())
      return fail("pwm_initialization_failed");
    for (const AnalogConfig* input : inputs()) {
      if (!usesNativeAdc(input->source)) continue;
      if (const char* error = initializeNativeInput(*input)) return fail(error);
    }
    if (boardUsesI2c(config_) && !beginI2c()) return fail("i2c_initialization_failed");
    if (config_.pumpCommandSource == PumpCommandSource::Gp8403) {
      // GP8403: zero BOTH channels before range change; never store to EEPROM.
      const uint8_t zeroBoth[] = {0, 0, 0, 0};
      const uint8_t range10V[] = {0x11};
      if (!writeRegister(config_.gp8403Address, 0x02, zeroBoth, sizeof(zeroBoth)) ||
          !writeRegister(config_.gp8403Address, 0x01, range10V, sizeof(range10V)) ||
          !writePumpCommand(0)) return fail("gp8403_initialization_failed");
    }
    for (const AnalogConfig* input : inputs()) {
      if (input->source == AnalogSource::Ads1115 && !probe(config_.ads1115Address))
        return fail("ads1115_not_responding");
    }
    ready_ = true;
    if (config_.relayKind == RelayKind::ShiftRegister595) setOe(true);
    pumpContactCommandAvailable_ = true;
    applied_ = safeOutputs();
    safeStopIssued_ = true;
    pumpTach_.begin();
    return true;
  }

  bool beginManualValves(const ManualValveConfig& config) {
    if (const char* error = validateManualValveConfig(config)) { valveError_ = error; return false; }
    // A rejected full profile can still fall back to manual valve control.
    // Keep that fallback from driving a relay explicitly assigned to the pump.
    if (config_.pumpContactBit >= 0 && (!config_.pumpContactActiveHigh ||
        std::find(config.bits.begin(), config.bits.end(), config_.pumpContactBit) != config.bits.end())) {
      valveError_ = "pump RUN bit must be separate and active-high for manual valve control";
      return false;
    }
    // If a full driver already owns GPIO, reuse it only when its relay interface
    // agrees with the confirmed rig. Never initialize a second competing driver.
    if (!simulation_ && ioInitialized_ && !manualInterfaceCompatible(config)) {
      valveError_ = "full relay interface differs from confirmed manual mapping";
      return false;
    }
    manualConfig_ = config;
    if (!simulation_) {
      if (!ioInitialized_) {
        digitalWrite(kManualOePin, HIGH);
        pinMode(kManualOePin, OUTPUT);
        for (int pin : {kManualDataPin, kManualClockPin, kManualLatchPin}) {
          digitalWrite(pin, LOW);
          pinMode(pin, OUTPUT);
        }
      }
      manualRelayInitialized_ = true;
      writeManualWord(0);
    }
    manualValvesReady_ = true;
    valveError_ = nullptr;
    return true;
  }

  bool applyManualValves(const std::array<bool, kValveCount>& valves) {
    if (!manualValvesReady_) return false;
    for (std::size_t index = 0; index < kValveCount; ++index)
      if (!manualValveSlotAllowed(index) && valves[index]) {
        valveError_ = "V6 is not installed; its wire slot must remain false";
        return false;
      }
    if (simulation_) return true;
    // Normally the core requires Stop before changing modes. Also handle the
    // narrow case of a just-completed recipe whose last output is not applied yet.
    if (ioInitialized_ && (applied_.pumpPercent > 0 || pumpRunPending_)) safeStop();
    if (ioInitialized_) setPumpContact(false);
    pumpRunPending_ = false;
    uint16_t word = 0;
    for (std::size_t index = 0; index < kManualValveCount; ++index)
      if (valves[kManualValveSlots[index]]) word |= static_cast<uint16_t>(1U << manualConfig_.bits[index]);
    if (!manualWordKnown_ || word != manualWord_) writeManualWord(word);
    manualModeActive_ = true;
    applied_.valves = valves;
    applied_.pumpPercent = 0;
    safeStopIssued_ = word == 0;
    return true;
  }

  bool apply(const Outputs& requested, uint32_t now = 0, bool allowPumpRun = false,
             bool allowFlowAdjustment = false, bool allowSequencePaths = false) {
    if (simulation_) return true;
    if (!ready_) return false;
    if (!validOutputs(requested)) return fail("invalid_outputs");
    if (hasAbsentValve6(config_) && requested.valves[kValve6Slot])
      return fail("V6 is not installed; its wire slot must remain false");
    if (const char* error = pumpOutputLimitError(requested, config_.pumpLimits, allowSequencePaths)) return fail(error);
    if (requested == applied_) {
      // Only the main loop passes allowPumpRun, after the current safety tick.
      // Sensor acquisition and serial ACK paths never release this contact.
      if (pumpRunPending_ && allowPumpRun &&
          static_cast<uint32_t>(now - pumpCommandChangedMs_) >= config_.pwmSettleMs) {
        pumpRunPending_ = false;
        setPumpContact(true);
      }
      return true;
    }
    // Only the post-safety-tick loop may trim an already-running PWM command.
    // Starting, stopping or changing the valves still uses the RUN interlock.
    if (allowPumpRun && allowFlowAdjustment && pumpRunContactCommanded_ &&
        config_.pumpCommandSource == PumpCommandSource::PwmConverter &&
        requested.pumpPercent > 0 && applied_.pumpPercent > 0 && requested.valves == applied_.valves) {
      if (!writePumpCommand(requested.pumpPercent)) return fail("pwm_write_failed");
      applied_ = requested;
      return true;
    }
    // Disable pump while changing valves/speed; recipe must still include any
    // required hydraulic settling delays as explicit steps.
    setPumpContact(false);
    pumpRunPending_ = false;
    manualModeActive_ = false;
    manualWordKnown_ = false;
    safeStopIssued_ = false;
    writeValves(requested);
    if (!writePumpCommand(requested.pumpPercent))
      return fail(config_.pumpCommandSource == PumpCommandSource::Gp8403 ? "gp8403_write_failed" : "pwm_write_failed");
    if (requested.pumpPercent > 0) {
      if (config_.pumpCommandSource == PumpCommandSource::PwmConverter) {
        pumpCommandChangedMs_ = now;
        pumpRunPending_ = true;
      } else setPumpContact(true);
    }
    applied_ = requested;
    safeStopIssued_ = requested == safeOutputs();
    return true;
  }

  // Open the contact before changing pump command or valve states. Hardware
  // must independently fail safe, including while the ESP32 is resetting.
  void safeStop() {
    pumpRunPending_ = false;
    if (simulation_ || (!ioInitialized_ && !manualRelayInitialized_)) return;
    if (ioInitialized_) setPumpContact(false);
    if (pwmInitialized_ && !writePumpPwmDuty(0) && ready_) {
      ready_ = false;
      error_ = "pwm_stop_failed";
    }
    if (manualRelayInitialized_ && (!ioInitialized_ || manualModeActive_)) {
      if (!manualWordKnown_ || manualWord_ != 0) writeManualWord(0);
      manualModeActive_ = false;
      safeStopIssued_ = true;
      applied_ = Outputs{};  // Manual rest is all LOW, independent of the full process profile.
      return;
    }
    if (safeStopIssued_) return;
    safeStopIssued_ = true;
    writeValves(safeOutputs());
    manualWordKnown_ = false;
    if (ioInitialized_ && config_.pumpCommandSource == PumpCommandSource::Gp8403 && i2cInitialized_) writePumpCommand(0);
    applied_ = safeOutputs();
  }

  void sample(uint32_t now, bool valveOnly = false) {
    if (simulation_) return;
    pumpTach_.sample(now);
    if (!ready_ && !sensorMonitoringOnly_) return;
    if (ready_ && !valveOnly && config_.pumpCommandSource == PumpCommandSource::Gp8403 &&
        static_cast<uint32_t>(now - lastHealthMs_) >= 1000) {
      lastHealthMs_ = now;
      if (!probe(config_.gp8403Address)) { fail("gp8403_disconnected"); return; }
    }
    if (static_cast<uint32_t>(now - lastNativeSampleMs_) >= kNativeAdcSampleIntervalMs) {
      lastNativeSampleMs_ = now;
      auto configurations = inputs();
      auto destinations = readings();
      for (std::size_t i = 0; i < configurations.size(); ++i) {
        const auto& input = *configurations[i];
        if (sensorMonitoringOnly_ && &input != &config_.pressure &&
            (&input != &config_.flow || !monitoringFlowReady_)) continue;
        if (!usesNativeAdc(input.source)) continue;
        const auto millivolts = readNativeMillivolts(input);
        const double pinVolts = millivolts ? *millivolts / 1000.0 : NAN;
        *destinations[i] = calibratedReading(input, pinVolts, now);
        if (&input == &config_.pressure) {
          pressureAdcMillivolts_ = millivolts;
          measurements_.pressureBelowAdcRange = pinVolts > 0 && pinVolts < input.minPinVolts;
        }
        if (&input == &config_.flow) flowAdcMillivolts_ = millivolts;
        sensorReadState_[i] = !millivolts ? SensorReadState::Unavailable :
            (destinations[i]->valid ? SensorReadState::Reading : SensorReadState::OutOfRange);
      }
    }
    if (i2cInitialized_ && boardUsesAds(config_)) sampleAds(now);
  }

  bool sensorTestAvailable(bool factoryProfile) const {
    return factoryProfile && !simulation_ && !ioInitialized_;
  }

  const char* readSensorTestInputs(bool factoryProfile, State state, SensorTestMillivolts& result,
                                  SensorTestScope scope = SensorTestScope::IdleOnly) {
    if (!sensorTestAvailable(factoryProfile)) return "sensor input test requires factory physical firmware";
    const bool liveManualValves = scope == SensorTestScope::IdleOrManualValves && state == State::ManualValves;
    if (state != State::Idle && !liveManualValves)
      return "stop the controller before reading sensor test inputs";

    // Report the pin voltages separately from calibrated Measurements.
    constexpr int pressurePin = 34;
    constexpr int flowPin = 36;
    constexpr int pumpFeedbackPin = 39;
    if (!sensorTestPinsInitialized_) {
      for (int pin : {pressurePin, flowPin, pumpFeedbackPin}) pinMode(pin, INPUT);
      // The planned divider yields up to 1 V for pressure and flow, and 2 V for feedback.
      analogSetPinAttenuation(pressurePin, ADC_2_5db);
      analogSetPinAttenuation(flowPin, ADC_2_5db);
      analogSetPinAttenuation(pumpFeedbackPin, ADC_11db);
      sensorTestPinsInitialized_ = true;
    }
    result = {analogReadMilliVolts(pressurePin), analogReadMilliVolts(flowPin), analogReadMilliVolts(pumpFeedbackPin)};
    return nullptr;
  }

  bool ready() const { return ready_; }
  bool sensorMonitoringOnly() const { return sensorMonitoringOnly_; }
  bool valveControlReady() const { return manualValvesReady_; }
  const std::array<int, kManualValveCount>& manualValveBits() const { return manualConfig_.bits; }
  const char* valveError() const { return valveError_ ? valveError_ : "valve_control_not_ready"; }
  const char* error() const { return error_; }
  const Measurements& measurements() const { return measurements_; }
  std::optional<uint32_t> pressureAdcMillivolts(uint32_t now) const {
    if ((!ready_ && !sensorMonitoringOnly_) ||
        static_cast<uint32_t>(now - measurements_.pressure.acquiredMs) > 2 * kNativeAdcSampleIntervalMs)
      return std::nullopt;
    return pressureAdcMillivolts_;
  }
  std::optional<uint32_t> flowAdcMillivolts(uint32_t now) const {
    if ((!ready_ && !monitoringFlowReady_) ||
        static_cast<uint32_t>(now - measurements_.flow.acquiredMs) > 2 * kNativeAdcSampleIntervalMs)
      return std::nullopt;
    return flowAdcMillivolts_;
  }
  std::optional<uint32_t> pumpFeedbackAdcMillivolts(uint32_t now) const {
    if (static_cast<uint32_t>(now - measurements_.pumpFeedback.acquiredMs) > 2 * kNativeAdcSampleIntervalMs)
      return std::nullopt;
    return pumpFeedbackAdcMillivolts_;
  }
  std::optional<double> adsPinVolts(std::size_t index, uint32_t now) const {
    if (index >= adsPinVolts_.size() || (!ready_ && !sensorMonitoringOnly_) ||
        static_cast<uint32_t>(now - adsPinAcquiredMs_[index]) > 2 * kNativeAdcSampleIntervalMs)
      return std::nullopt;
    return adsPinVolts_[index];
  }
  std::optional<double> pressureAdcVolts(uint32_t now) const { return adsPinVolts(0, now); }
  std::optional<double> flowAdcVolts(uint32_t now) const { return adsPinVolts(1, now); }
  std::optional<double> pumpFeedbackAdcVolts(uint32_t now) const { return adsPinVolts(2, now); }
  bool pumpContactCommandAvailable() const { return pumpContactCommandAvailable_; }
  bool pumpRunContactCommanded() const { return pumpRunContactCommanded_; }
  std::optional<PumpPwmReadback> pumpPwmReadback() const {
    if (simulation_ || !pwmInitialized_ || config_.pumpCommandSource != PumpCommandSource::PwmConverter ||
        !outputCapablePin(config_.pumpPwmPin) || config_.pumpPwmResolutionBits < 8 ||
        config_.pumpPwmResolutionBits > 16) return std::nullopt;
    const auto mode = static_cast<ledc_mode_t>(config_.pumpPwmChannel / 8);
    const auto channel = static_cast<ledc_channel_t>(config_.pumpPwmChannel % 8);
    const auto timer = static_cast<ledc_timer_t>((config_.pumpPwmChannel / 2) % 4);
    // Query the peripheral registers every time, including after Stop/fault.
    // Pin and bit width describe this driver's initialized channel mapping;
    // frequency/duty are independent of the requested pump percentage.
    const uint32_t frequency = ledc_get_freq(mode, timer);
    const uint32_t duty = ledc_get_duty(mode, channel);
    if (frequency < 22 || frequency > 20000 || duty > (1UL << config_.pumpPwmResolutionBits))
      return std::nullopt;
    return PumpPwmReadback{config_.pumpPwmPin, frequency, duty, config_.pumpPwmResolutionBits};
  }
  const char* pumpTachStatus(uint32_t now) const { return simulation_ ? nullptr : pumpTach_.status(now); }
  bool readPumpRpm(uint32_t now, double& rpm) const { return pumpTach_.readRpm(now, rpm); }
  const char* sensorStatus(std::size_t index, uint32_t now) const {
    const auto configured = inputs();
    const std::array<const Reading*, 3> measured{{&measurements_.pressure, &measurements_.flow, &measurements_.pumpFeedback}};
    if (index >= configured.size()) return "not_configured";
    if (sensorMonitoringOnly_ && configured[index]->source == AnalogSource::Ads1115 &&
        sensorReadState_[index] == SensorReadState::Unavailable) return "hardware_unavailable";
    const bool canRead = ready_ || (index == 1 && monitoringFlowReady_) ||
        (sensorMonitoringOnly_ && i2cInitialized_ && configured[index]->source == AnalogSource::Ads1115);
    return classifySensorStatus(config_, *configured[index], *measured[index], sensorReadState_[index],
                                profileValidated_ || canRead, canRead, simulation_, now);
  }

 private:
  bool beginI2c() {
    if (config_.i2cClockHz < 10000 || config_.i2cClockHz > 400000 ||
        !Wire.begin(config_.i2cSdaPin, config_.i2cSclPin, config_.i2cClockHz)) return false;
    Wire.setTimeOut(20);
    i2cInitialized_ = true;
    return true;
  }

  void beginAdsMonitoring() {
    // The manual relay driver owns these pins even without a full pump profile.
    const auto availableI2cPin = [this](int pin) {
      return outputCapablePin(pin) && pin != kManualDataPin && pin != kManualClockPin &&
          pin != kManualLatchPin && pin != kManualOePin && pin != 4 &&
          pin != config_.pumpPwmPin && pin != config_.pumpContactPin;
    };
    if (!availableI2cPin(config_.i2cSdaPin) || !availableI2cPin(config_.i2cSclPin) ||
        config_.i2cSdaPin == config_.i2cSclPin) {
      error_ = "ADS1115 I2C pins invalid or conflicting with relay board";
      return;
    }
    if (config_.ads1115Address < 0x48 || config_.ads1115Address > 0x4b) {
      error_ = "ADS1115 address must be 0x48-0x4b";
      return;
    }
    const auto configured = inputs();
    std::array<bool, 4> channels{};
    for (const auto* input : configured) {
      if (input->source != AnalogSource::Ads1115) continue;
      const int channel = input->adsChannel;
      if (channel < 0 || channel >= static_cast<int>(channels.size()) || channels[channel]) {
        error_ = "ADS1115 channel invalid or duplicated";
        return;
      }
      channels[channel] = true;
    }
    sensorMonitoringOnly_ = true;
    if (!beginI2c()) {
      for (std::size_t index = 0; index < configured.size(); ++index) {
        if (configured[index]->source == AnalogSource::Ads1115)
          sensorReadState_[index] = SensorReadState::Unavailable;
      }
      error_ = "i2c_initialization_failed";
      return;
    }
    // Conversions retry if the ADS1115 is temporarily absent.
    monitoringFlowReady_ = config_.flow.source == AnalogSource::Ads1115;
    error_ = "pressure_calibration_pending";
  }

  static const char* initializeNativeInput(const AnalogConfig& input) {
    pinMode(input.pin, INPUT);
    const bool lowRange = input.nativeAdcAttenuation == NativeAdcAttenuation::Db2_5;
    if (input.source == AnalogSource::NativeAdc1) {
      analogSetPinAttenuation(input.pin, lowRange ? ADC_2_5db : ADC_11db);
    } else if (adc2_config_channel_atten(adc2Channel(input.pin), lowRange ? ADC_ATTEN_DB_2_5 : ADC_ATTEN_DB_12) != ESP_OK) {
      return "adc2_initialization_failed";
    } else if (input.nativeAdc2Pulldown && rtc_gpio_pulldown_en(static_cast<gpio_num_t>(input.pin)) != ESP_OK) {
      return "adc2_pulldown_initialization_failed";
    }
    return nullptr;
  }

  static adc2_channel_t adc2Channel(int pin) {
    return pin == 27 ? ADC2_CHANNEL_7 : ADC2_CHANNEL_9;
  }

  static std::optional<uint32_t> readNativeMillivolts(const AnalogConfig& input) {
    if (input.source == AnalogSource::NativeAdc1) return analogReadMilliVolts(input.pin);

    // Arduino's analogReadMilliVolts can turn an ADC2 driver failure into a
    // calibrated zero-code voltage. Keep failure distinct from low pressure.
    int raw = 0;
    if (adc2_get_raw(adc2Channel(input.pin), ADC_WIDTH_BIT_12, &raw) != ESP_OK) return std::nullopt;
    const auto attenuation = input.nativeAdcAttenuation == NativeAdcAttenuation::Db2_5 ? ADC_ATTEN_DB_2_5 : ADC_ATTEN_DB_12;
    esp_adc_cal_characteristics_t calibration{};
    esp_adc_cal_characterize(ADC_UNIT_2, attenuation, ADC_WIDTH_BIT_12, 1100, &calibration);
    return esp_adc_cal_raw_to_voltage(raw, &calibration);
  }

  static constexpr int kManualDataPin = 14;
  static constexpr int kManualClockPin = 13;
  static constexpr int kManualLatchPin = 12;
  static constexpr int kManualOePin = 5;
  bool manualInterfaceCompatible(const ManualValveConfig& manual) const {
    if (config_.relayKind != RelayKind::ShiftRegister595 || config_.shiftBitCount != 16 ||
        config_.shiftDataPin != kManualDataPin || config_.shiftClockPin != kManualClockPin ||
        config_.shiftLatchPin != kManualLatchPin || config_.shiftOePin != kManualOePin ||
        !config_.shiftOeActiveLow || !config_.shiftMsbFirst || config_.shiftUnusedLevels != 0) return false;
    for (std::size_t index = 0; index < kValveCount; ++index) {
      if (config_.safeValves[index] || !config_.valveActiveHigh[index]) return false;
    }
    for (std::size_t index = 0; index < kManualValveCount; ++index)
      if (config_.valveBits[kManualValveSlots[index]] != manual.bits[index]) return false;
    return true;
  }
  void writeManualWord(uint16_t word) {
    digitalWrite(kManualOePin, HIGH);
    digitalWrite(kManualLatchPin, LOW);
    for (int bit = 15; bit >= 0; --bit) {
      digitalWrite(kManualClockPin, LOW);
      digitalWrite(kManualDataPin, (word >> bit) & 1U);
      digitalWrite(kManualClockPin, HIGH);
    }
    digitalWrite(kManualLatchPin, HIGH);
    digitalWrite(kManualOePin, LOW);  // Hold the commanded levels, including all-off LOW.
    shiftWord_ = word;
    manualWord_ = word;
    manualWordKnown_ = true;
  }
  std::array<const AnalogConfig*, 3> inputs() const {
    return {{&config_.pressure, &config_.flow, &config_.pumpFeedback}};
  }
  std::array<Reading*, 3> readings() {
    return {{&measurements_.pressure, &measurements_.flow, &measurements_.pumpFeedback}};
  }
  Outputs safeOutputs() const { Outputs safe; safe.valves = config_.safeValves; return safe; }
  bool fail(const char* reason) {
    error_ = reason;
    ready_ = false;
    safeStop();
    return false;
  }
  void setOe(bool enabled) {
    digitalWrite(config_.shiftOePin, config_.shiftOeActiveLow ? !enabled : enabled);
  }
  void setPumpContact(bool run) {
    pumpRunContactCommanded_ = run;
    if (config_.pumpContactBit == -1) {
      digitalWrite(config_.pumpContactPin, run == config_.pumpContactActiveHigh);
      return;
    }
    const uint16_t mask = static_cast<uint16_t>(1U << config_.pumpContactBit);
    const uint16_t word = run ? (shiftWord_ | mask) : (shiftWord_ & ~mask);
    // Keep the other contacts in their last latched state when opening RUN.
    if (word != shiftWord_) writeShiftWord(word);
  }
  void writeValves(const Outputs& outputs) {
    if (config_.relayKind == RelayKind::DirectGpio) {
      for (std::size_t i = 0; i < kValveCount; ++i)
        digitalWrite(config_.valvePins[i], outputs.valves[i] == config_.valveActiveHigh[i]);
      return;
    }
    // Validation reserves the contact bit outside the valve map and keeps it
    // LOW in shiftUnusedLevels. Only setPumpContact(true) can close RUN.
    writeShiftWord(shiftLevels(config_, outputs));
  }
  void writeShiftWord(uint16_t levels) {
    digitalWrite(config_.shiftLatchPin, LOW);
    for (int serialIndex = 0; serialIndex < config_.shiftBitCount; ++serialIndex) {
      const int bit = config_.shiftMsbFirst ? config_.shiftBitCount - 1 - serialIndex : serialIndex;
      digitalWrite(config_.shiftClockPin, LOW);
      digitalWrite(config_.shiftDataPin, (levels >> bit) & 1U);
      digitalWrite(config_.shiftClockPin, HIGH);
    }
    digitalWrite(config_.shiftLatchPin, HIGH);
    shiftWord_ = levels;
  }
  bool probe(uint8_t address) {
    Wire.beginTransmission(address);
    return Wire.endTransmission() == 0;
  }
  bool writeRegister(uint8_t address, uint8_t reg, const uint8_t* bytes, std::size_t count) {
    Wire.beginTransmission(address);
    Wire.write(reg);
    Wire.write(bytes, count);
    return Wire.endTransmission() == 0;
  }
  bool readRegister16(uint8_t address, uint8_t reg, uint16_t& value) {
    Wire.beginTransmission(address);
    Wire.write(reg);
    if (Wire.endTransmission(false) != 0 || Wire.requestFrom(address, static_cast<uint8_t>(2)) != 2) return false;
    const int high = Wire.read();
    const int low = Wire.read();
    if (high < 0 || low < 0) return false;
    value = static_cast<uint16_t>((high << 8) | low);
    return true;
  }
  bool beginPumpPwm() {
    // Hold LOW as GPIO before attaching the peripheral. Preload zero duty on
    // the dedicated channel, which may have retained a previous timer value.
    digitalWrite(config_.pumpPwmPin, LOW);
    pinMode(config_.pumpPwmPin, OUTPUT);
    const double actualHz = ledcSetup(config_.pumpPwmChannel, config_.pumpPwmFrequencyHz,
                                      config_.pumpPwmResolutionBits);
    if (!std::isfinite(actualHz) || actualHz < 22 || actualHz > 20000) return false;
    // Arduino's ledcAttachPin/ledcWrite are void and discard driver errors.
    // Use its documented channel/timer mapping with checked ESP-IDF calls.
    ledc_channel_config_t channel{};
    channel.gpio_num = config_.pumpPwmPin;
    channel.speed_mode = pwmMode();
    channel.channel = pwmChannel();
    channel.intr_type = LEDC_INTR_DISABLE;
    channel.timer_sel = static_cast<ledc_timer_t>((config_.pumpPwmChannel / 2) % 4);
    channel.duty = 0;  // Explicit zero, never attach a stale global duty value.
    channel.hpoint = 0;
    if (ledc_channel_config(&channel) != ESP_OK) {
      ledc_stop(pwmMode(), pwmChannel(), 0);
      return false;
    }
    pwmInitialized_ = true;
    return true;
  }
  ledc_mode_t pwmMode() const { return static_cast<ledc_mode_t>(config_.pumpPwmChannel / 8); }
  ledc_channel_t pwmChannel() const { return static_cast<ledc_channel_t>(config_.pumpPwmChannel % 8); }
  bool writePumpPwmDuty(uint32_t duty) {
    if (ledc_set_duty(pwmMode(), pwmChannel(), duty) != ESP_OK ||
        ledc_update_duty(pwmMode(), pwmChannel()) != ESP_OK) {
      ledc_stop(pwmMode(), pwmChannel(), 0);  // Best effort; STOP uses a separate contact.
      return false;
    }
    return true;
  }
  bool writePumpCommand(double percent) {
    if (!validOutputs(Outputs{{}, percent})) return false;
    if (config_.pumpCommandSource == PumpCommandSource::PwmConverter) {
      uint32_t duty = 0;
      if (!pwmInitialized_ || !encodePumpPwmDuty(percent, config_.pumpPwmResolutionBits, duty)) return false;
      return writePumpPwmDuty(duty);  // Register success is not measured converter feedback.
    }
    if (!i2cInitialized_) return false;
    const uint32_t millivolts = static_cast<uint32_t>(std::lround(percent * 100.0));
    const uint16_t code = static_cast<uint16_t>((millivolts * 4095U / 10000U) << 4);
    const uint8_t bytes[] = {static_cast<uint8_t>(code), static_cast<uint8_t>(code >> 8)};
    return writeRegister(config_.gp8403Address, config_.gp8403Channel == 0 ? 0x02 : 0x04, bytes, sizeof(bytes));
  }
  void recordAdsReading(std::size_t index, std::optional<double> volts, uint32_t now) {
    const auto configured = inputs();
    Reading& reading = *readings()[index];
    reading = calibratedReading(config_, *configured[index], volts.value_or(NAN), now);
    sensorReadState_[index] = !volts ? SensorReadState::Unavailable :
        (reading.valid ? SensorReadState::Reading : SensorReadState::OutOfRange);
    adsPinVolts_[index] = volts && std::isfinite(*volts) && *volts >= -4.096 && *volts <= 3.3
        ? volts : std::nullopt;
    adsPinAcquiredMs_[index] = now;
    const std::array<std::optional<uint32_t>*, 3> adcMillivolts{{
        &pressureAdcMillivolts_, &flowAdcMillivolts_, &pumpFeedbackAdcMillivolts_}};
    auto& millivolts = *adcMillivolts[index];
    millivolts.reset();
    if (volts && *volts <= 3.3)
      millivolts = static_cast<uint32_t>(std::lround(std::max(0.0, *volts) * 1000.0));
  }

  void sampleAds(uint32_t now) {
    const auto configurations = inputs();
    const auto elapsed = static_cast<uint32_t>(now - adsStartedMs_);
    if (elapsed < 9) return;
    if (adsPending_) {
      uint16_t conversionConfig = 0;
      uint16_t raw = 0;
      std::optional<double> volts;
      if (readRegister16(config_.ads1115Address, 0x01, conversionConfig)) {
        if (conversionConfig & 0x8000) {
          if (readRegister16(config_.ads1115Address, 0x00, raw))
            volts = static_cast<int16_t>(raw) * (4.096 / 32768.0);
        } else if (elapsed <= 30) return;
      }
      recordAdsReading(adsInputIndex_, volts, now);
      adsPending_ = false;
      adsInputIndex_ = (adsInputIndex_ + 1) % configurations.size();
    }
    for (std::size_t attempts = 0; attempts < configurations.size(); ++attempts) {
      const auto& input = *configurations[adsInputIndex_];
      if (input.source == AnalogSource::Ads1115) {
        // TI ADS1115: OS=start, MUX=single-ended AINx, PGA=+/-4.096 V,
        // MODE=single-shot, DR=128 SPS, comparator disabled. Inputs still must
        // remain inside the actual 3.3 V supply rails; PGA range is not tolerance.
        const uint16_t configWord = static_cast<uint16_t>(0x8383U | ((4U + input.adsChannel) << 12));
        const uint8_t bytes[] = {static_cast<uint8_t>(configWord >> 8), static_cast<uint8_t>(configWord)};
        adsStartedMs_ = now;
        adsPending_ = writeRegister(config_.ads1115Address, 0x01, bytes, sizeof(bytes));
        if (!adsPending_) {
          recordAdsReading(adsInputIndex_, std::nullopt, now);
          adsInputIndex_ = (adsInputIndex_ + 1) % configurations.size();
        }
        break;
      }
      adsInputIndex_ = (adsInputIndex_ + 1) % configurations.size();
    }
  }

  BoardConfig config_;
  bool simulation_;
  PumpTach pumpTach_;
  ManualValveConfig manualConfig_;
  bool manualValvesReady_ = false;
  bool manualRelayInitialized_ = false;
  bool manualModeActive_ = false;
  bool manualWordKnown_ = false;
  uint16_t manualWord_ = 0;
  uint16_t shiftWord_ = 0;
  const char* valveError_ = "valve_control_not_ready";
  bool profileValidated_ = false;
  bool ioInitialized_ = false;
  bool i2cInitialized_ = false;
  bool pwmInitialized_ = false;
  bool pumpRunPending_ = false;
  bool pumpContactCommandAvailable_ = false;
  bool pumpRunContactCommanded_ = false;
  uint32_t pumpCommandChangedMs_ = 0;
  bool ready_ = false;
  bool sensorMonitoringOnly_ = false;
  bool monitoringFlowReady_ = false;
  bool sensorTestPinsInitialized_ = false;
  bool safeStopIssued_ = false;
  const char* error_ = "hardware_not_initialized";
  Outputs applied_;
  Measurements measurements_;
  std::optional<uint32_t> pressureAdcMillivolts_;
  std::optional<uint32_t> flowAdcMillivolts_;
  std::optional<uint32_t> pumpFeedbackAdcMillivolts_;
  std::array<std::optional<double>, 3> adsPinVolts_;
  std::array<uint32_t, 3> adsPinAcquiredMs_{};
  std::array<SensorReadState, 3> sensorReadState_{{SensorReadState::Never, SensorReadState::Never, SensorReadState::Never}};
  uint32_t lastNativeSampleMs_ = 0;
  uint32_t lastHealthMs_ = 0;
  uint32_t adsStartedMs_ = 0;
  std::size_t adsInputIndex_ = 0;
  bool adsPending_ = false;
};

}  // namespace basu
