#pragma once

#include "ControlCore.h"

namespace basu {

enum class RelayKind { DirectGpio, ShiftRegister595 };
enum class AnalogSource { Disabled, NativeAdc1, Ads1115, NativeAdc2 };
enum class NativeAdcAttenuation { Db11, Db2_5 };
enum class PumpCommandSource { Gp8403, PwmConverter };

struct AnalogConfig {
  AnalogSource source = AnalogSource::Disabled;
  int pin = -1;
  int adsChannel = -1;
  bool calibrationVerified = false;
  double unitsPerVolt = 1;
  double offset = 0;
  double minPinVolts = 0;
  double maxPinVolts = 3.0;
  double minValue = -1000000;
  double maxValue = 1000000;
  bool rejectRails = true;
  double adsZeroToleranceVolts = 0;  // Explicit ADS-only tolerance for measured near-zero codes.
  NativeAdcAttenuation nativeAdcAttenuation = NativeAdcAttenuation::Db11;
  bool nativeAdc2Pulldown = false;  // Calibration must include the enabled pull-down's loading.
};

struct BoardConfig {
  // Default is the user's 16-channel candidate's DRIVER TYPE, not its unknown pin map.
  bool verifiedBoardConfig = false;
  bool safeProfileVerified = false;
  RelayKind relayKind = RelayKind::ShiftRegister595;
  std::array<int, kValveCount> valvePins{{-1, -1, -1, -1, -1, -1, -1}};
  std::array<int, kValveCount> valveBits{{-1, -1, -1, -1, -1, -1, -1}};
  std::array<bool, kValveCount> valveActiveHigh{{true, true, true, true, true, true, true}};
  std::array<bool, kValveCount> safeValves{};
  int shiftDataPin = -1;
  int shiftClockPin = -1;
  int shiftLatchPin = -1;
  int shiftOePin = -1;
  bool shiftOeActiveLow = true;
  uint8_t shiftBitCount = 16;
  bool shiftMsbFirst = true;
  uint16_t shiftUnusedLevels = 0;
  int pumpContactPin = -1;
  bool pumpContactActiveHigh = true;
  int i2cSdaPin = -1;
  int i2cSclPin = -1;
  uint32_t i2cClockHz = 100000;
  uint8_t gp8403Address = 0x58;
  uint8_t gp8403Channel = 0;
  bool gp8403InterfaceVerified = false;
  PumpCommandSource pumpCommandSource = PumpCommandSource::Gp8403;
  bool pwmConverterInterfaceVerified = false;
  int pumpPwmPin = -1;
  int pumpPwmChannel = 0;
  uint32_t pumpPwmFrequencyHz = 1000;
  int pumpPwmResolutionBits = 12;
  uint32_t pwmSettleMs = 0;  // No reviewed settling time is supplied by default.
  uint8_t ads1115Address = 0x48;
  AnalogConfig pressure;
  AnalogConfig flow;
  AnalogConfig pumpFeedback;
  bool extendedFlowZeroRangeVerified = false;  // Applies only to this board's flow input.
  double pressureLimitPsi = NAN;
  uint32_t sensorMaxAgeMs = 1000;
  uint32_t pressureStartupMs = 0;  // Optional bounded manual start below the native ADC range.
  int pumpContactBit = -1;  // Reviewed spare 595 bit; leave -1 for a separate GPIO contact.
  int pumpTachPin = -1;  // Set only for a reviewed, conditioned tach signal.
  uint16_t pumpTachPulsesPerRevolution = 100;  // Masterflex 75211-70 tach specification.
  PumpOperatingLimits pumpLimits;
};

inline bool outputCapablePin(int pin) {
  // Classic ESP32 only. Flash pins and UART0 pins are unavailable to this profile.
  return pin >= 0 && pin <= 33 && !(pin >= 6 && pin <= 11) && pin != 1 && pin != 3 &&
         pin != 20 && pin != 24 && !(pin >= 28 && pin <= 31);
}

inline bool usesNativeAdc(AnalogSource source) {
  return source == AnalogSource::NativeAdc1 || source == AnalogSource::NativeAdc2;
}

inline bool usesExtendedFlowZeroRange(const BoardConfig& board, const AnalogConfig& input) {
  return board.verifiedBoardConfig && board.safeProfileVerified && board.extendedFlowZeroRangeVerified &&
         &input == &board.flow;
}

inline bool calibrationValid(const AnalogConfig& input, bool extendedFlowZeroRange = false) {
  // On classic ESP32 the recommended 2.5 dB ADC range is 0.100–1.250 V.
  const bool nativeRangeValid = !usesNativeAdc(input.source) ||
      input.nativeAdcAttenuation == NativeAdcAttenuation::Db11 ||
      (input.nativeAdcAttenuation == NativeAdcAttenuation::Db2_5 &&
       input.minPinVolts >= 0.100 && input.maxPinVolts <= 1.250);
  const double zeroTolerance = input.adsZeroToleranceVolts;
  const double maximumZeroTolerance = extendedFlowZeroRange ? 0.100 : 0.006;
  const bool adsZeroValid = std::isfinite(zeroTolerance) && zeroTolerance >= 0 && zeroTolerance <= maximumZeroTolerance &&
      (zeroTolerance == 0 ||
       (input.source == AnalogSource::Ads1115 && input.minPinVolts == 0 &&
        input.unitsPerVolt > 0 && std::isfinite(input.offset) && input.offset <= 0 &&
        -input.offset / input.unitsPerVolt <= zeroTolerance && !input.rejectRails &&
        input.minValue <= 0 && input.maxValue > 0));
  return nativeRangeValid && adsZeroValid && input.calibrationVerified && std::isfinite(input.unitsPerVolt) && input.unitsPerVolt != 0 &&
         std::isfinite(input.offset) && std::isfinite(input.minPinVolts) &&
         std::isfinite(input.maxPinVolts) && input.minPinVolts >= 0 &&
         input.maxPinVolts <= 3.3 && input.maxPinVolts > input.minPinVolts &&
         std::isfinite(input.minValue) && std::isfinite(input.maxValue) &&
         input.maxValue > input.minValue;
}

inline bool calibrationValid(const BoardConfig& board, const AnalogConfig& input) {
  return calibrationValid(input, usesExtendedFlowZeroRange(board, input));
}

inline bool boardUsesAds(const BoardConfig& config) {
  return config.pressure.source == AnalogSource::Ads1115 || config.flow.source == AnalogSource::Ads1115 ||
         config.pumpFeedback.source == AnalogSource::Ads1115;
}

inline bool boardUsesI2c(const BoardConfig& config) {
  return config.pumpCommandSource == PumpCommandSource::Gp8403 || boardUsesAds(config);
}

inline bool hasAbsentValve6(const BoardConfig& config) {
  return config.relayKind == RelayKind::ShiftRegister595 && config.valveBits[kValve6Slot] == -1;
}

inline const char* pumpCommandSourceName(PumpCommandSource source) {
  switch (source) {
    case PumpCommandSource::Gp8403: return "gp8403";
    case PumpCommandSource::PwmConverter: return "pwm_converter";
    default: return "invalid";
  }
}

inline bool encodePumpPwmDuty(double percent, int resolutionBits, uint32_t& duty) {
  if (!std::isfinite(percent) || percent < 0 || percent > 100 || resolutionBits < 8 || resolutionBits > 16)
    return false;
  // ESP-IDF accepts 2^resolution for constant HIGH at these 8-16 bit widths,
  // matching Arduino-ESP32's special handling of a full-scale analogWrite.
  const uint32_t maximum = 1U << resolutionBits;
  // Round to nearest code and saturate the register value to its configured width.
  duty = std::min(maximum, static_cast<uint32_t>(std::lround(percent * maximum / 100.0)));
  return true;
}

inline const char* validateBoardConfig(const BoardConfig& config) {
  if (!config.verifiedBoardConfig) return "board profile has not been verified";
  if (!config.safeProfileVerified || !std::isfinite(config.pressureLimitPsi) ||
      config.pressureLimitPsi <= 0 || config.sensorMaxAgeMs < 100 || config.sensorMaxAgeMs > 3000)
    return "verified safe states, positive pressure limit and sensor age are required";
  if (!std::isfinite(config.pumpLimits.maxPercent) ||
      config.pumpLimits.maxPercent < 0 || config.pumpLimits.maxPercent > 100)
    return "pump profile limit must be finite and 0-100";
  if (config.pumpLimits.requiredValves && hasAbsentValve6(config) &&
      (*config.pumpLimits.requiredValves)[kValve6Slot])
    return "pump valve path includes absent V6";
  const auto& sequencePaths = config.pumpLimits.sequencePumpPaths;
  for (auto it = sequencePaths.begin(); it != sequencePaths.end(); ++it) {
    if (!*it) continue;
    const auto& path = **it;
    if (!config.pumpLimits.requiredValves || config.pumpCommandSource != PumpCommandSource::PwmConverter ||
        !std::any_of(path.valves.begin(), path.valves.end(), [](bool open) { return open; }) ||
        (hasAbsentValve6(config) && path.valves[kValve6Slot]) ||
        path.valves == *config.pumpLimits.requiredValves ||
        !std::isfinite(path.maxPercent) || path.maxPercent <= 0 || path.maxPercent > config.pumpLimits.maxPercent)
      return "invalid sequence pump path or speed limit";
    if (std::any_of(sequencePaths.begin(), it,
        [&path](const auto& other) { return other && other->valves == path.valves; }))
      return "duplicate sequence pump path";
  }
  if (config.pumpCommandSource == PumpCommandSource::Gp8403) {
    if (!config.gp8403InterfaceVerified || config.gp8403Address < 0x58 ||
        config.gp8403Address > 0x5f || config.gp8403Channel > 1)
      return "GP8403 interface is not verified";
  } else if (config.pumpCommandSource == PumpCommandSource::PwmConverter) {
    if (!config.pwmConverterInterfaceVerified || config.pumpPwmChannel < 0 || config.pumpPwmChannel > 15 ||
        config.pumpPwmFrequencyHz < 22 || config.pumpPwmFrequencyHz > 20000 ||
        config.pumpPwmResolutionBits < 8 || config.pumpPwmResolutionBits > 16 ||
        config.pwmSettleMs < 10 || config.pwmSettleMs > 5000)
      return "PWM converter interface, channel, frequency or resolution is not verified";
  } else return "unknown pump command source";
  if (config.pressure.source == AnalogSource::Disabled) return "physical operation requires pressure input";
  if (config.pressureStartupMs &&
      (config.pressureStartupMs > kMaxPressureStartupMs || !config.pumpLimits.requiredValves ||
       config.pumpCommandSource != PumpCommandSource::PwmConverter || !usesNativeAdc(config.pressure.source) ||
       config.pressure.nativeAdcAttenuation != NativeAdcAttenuation::Db2_5 || config.pressure.unitsPerVolt <= 0 ||
       config.pressure.minPinVolts * config.pressure.unitsPerVolt + config.pressure.offset >= config.pressureLimitPsi))
    return "pressure startup requires a bounded PWM profile with a low-range native pressure input";
  std::array<bool, 40> used{};
  // On the selected X16 PCB GPIO4 may serve the shift-register clear input.
  // New PWM profiles must leave it alone; legacy GP8403 profiles are unchanged.
  if (config.pumpCommandSource == PumpCommandSource::PwmConverter) used[4] = true;
  auto reserve = [&used](int pin) {
    if (!outputCapablePin(pin) || used[pin]) return false;
    used[pin] = true;
    return true;
  };
  if (config.pumpContactBit == -1) {
    if (!reserve(config.pumpContactPin)) return "pump contact pin invalid, reserved or conflicting";
  } else if (config.pumpContactBit < 0 || config.pumpContactPin != -1 ||
             config.relayKind != RelayKind::ShiftRegister595 || !config.pumpContactActiveHigh) {
    return "pump RUN bit requires a 595 relay chain, active-high RUN and no contact GPIO";
  }
  if (boardUsesI2c(config) || config.i2cSdaPin != -1 || config.i2cSclPin != -1) {
    if (config.i2cClockHz < 10000 || config.i2cClockHz > 400000)
      return "I2C clock must be 10000-400000 Hz";
    if (!reserve(config.i2cSdaPin) || !reserve(config.i2cSclPin))
      return "I2C pins invalid or conflicting";
  }
  if (config.pumpCommandSource == PumpCommandSource::PwmConverter) {
    if (config.pumpPwmPin == 5 || config.pumpPwmPin == 12 || config.pumpPwmPin == 13 ||
        config.pumpPwmPin == 14 || !reserve(config.pumpPwmPin))
      return "PWM output pin invalid, reserved or conflicting";
  }
  if (config.relayKind == RelayKind::DirectGpio) {
    for (int pin : config.valvePins) if (!reserve(pin)) return "valve GPIO invalid or conflicting";
  } else if (config.relayKind == RelayKind::ShiftRegister595) {
    if (config.shiftBitCount != 8 && config.shiftBitCount != 16)
      return "74HC595 driver supports an explicit 8 or 16 bit chain";
    if (!reserve(config.shiftDataPin) || !reserve(config.shiftClockPin) ||
        !reserve(config.shiftLatchPin) || !reserve(config.shiftOePin))
      return "74HC595 pins invalid or conflicting";
    std::array<bool, 16> mapped{};
    for (std::size_t slot = 0; slot < kValveCount; ++slot) {
      if (slot == kValve6Slot && hasAbsentValve6(config)) {
        if (config.safeValves[slot]) return "absent V6 must be off in the safe valve state";
        continue;
      }
      const int bit = config.valveBits[slot];
      if (bit < 0 || bit >= config.shiftBitCount || mapped[bit]) return "74HC595 valve bits invalid or duplicated";
      mapped[bit] = true;
    }
    if (config.pumpContactBit >= 0) {
      const int bit = config.pumpContactBit;
      if (bit >= config.shiftBitCount || mapped[bit] || (config.shiftUnusedLevels & (1U << bit)))
        return "pump RUN bit must be spare, in range and LOW at rest";
    }
  } else return "unknown relay interface";
  bool usesAds = false;
  std::array<bool, 4> adsChannels{};
  for (const AnalogConfig* input : {&config.pressure, &config.flow, &config.pumpFeedback}) {
    if (input->nativeAdc2Pulldown && input->source != AnalogSource::NativeAdc2)
      return "internal pull-down requires a native ADC2 input";
    if (input->source == AnalogSource::Disabled) continue;
    if (!calibrationValid(config, *input)) return "sensor calibration or protected pin voltage range invalid";
    if (input->source == AnalogSource::NativeAdc1) {
      if (input->pin < 32 || input->pin > 39 || used[input->pin]) return "ADC1 pin invalid or conflicting";
      used[input->pin] = true;
    } else if (input->source == AnalogSource::NativeAdc2) {
      if ((input->pin != 26 && input->pin != 27) || used[input->pin]) return "ADC2 pin invalid or conflicting";
      used[input->pin] = true;
    } else if (input->source == AnalogSource::Ads1115) {
      usesAds = true;
      if (input->adsChannel < 0 || input->adsChannel > 3 || adsChannels[input->adsChannel])
        return "ADS1115 channel invalid or duplicated";
      adsChannels[input->adsChannel] = true;
    } else return "unknown analog input source";
  }
  if (usesAds && (config.ads1115Address < 0x48 || config.ads1115Address > 0x4b))
    return "ADS1115 address must be 0x48-0x4b";
  const int tachPin = config.pumpTachPin;
  if (tachPin != -1) {
    // The PCNT driver enables the GPIO pull-up. Exclude input-only pins,
    // boot-strapping pins and the candidate shift-register clear pin.
    if (!outputCapablePin(tachPin) || tachPin == 0 || tachPin == 2 || tachPin == 4 ||
        tachPin == 5 || tachPin == 12 || tachPin == 15 || used[tachPin])
      return "pump tach pin invalid, reserved or conflicting";
    if (config.pumpTachPulsesPerRevolution == 0) return "pump tach pulses per revolution must be positive";
  }
  return nullptr;
}

inline uint16_t shiftLevels(const BoardConfig& config, const Outputs& outputs) {
  uint16_t levels = config.shiftUnusedLevels;
  for (std::size_t i = 0; i < kValveCount; ++i) {
    if (i == kValve6Slot && hasAbsentValve6(config)) continue;
    const bool high = outputs.valves[i] == config.valveActiveHigh[i];
    const uint16_t bit = static_cast<uint16_t>(1U << config.valveBits[i]);
    levels = high ? (levels | bit) : (levels & ~bit);
  }
  return levels;
}

inline Reading calibratedReading(const AnalogConfig& config, double pinVolts, uint32_t now,
                                 bool extendedFlowZeroRange = false) {
  Reading reading;
  reading.acquiredMs = now;
  reading.value = pinVolts * config.unitsPerVolt + config.offset;
  const bool validCalibration = calibrationValid(config, extendedFlowZeroRange);
  const bool adsZero = validCalibration && config.adsZeroToleranceVolts > 0;
  const double minimumPinVolts = adsZero ? -config.adsZeroToleranceVolts : config.minPinVolts;
  // A real completed ADS conversion can have a slightly negative ground code.
  // Preserve the raw voltage elsewhere; this only normalizes its engineering zero.
  if (adsZero && std::isfinite(pinVolts) && pinVolts >= minimumPinVolts &&
      pinVolts <= -config.offset / config.unitsPerVolt) reading.value = 0;
  reading.valid = validCalibration && std::isfinite(pinVolts) &&
                  pinVolts >= minimumPinVolts && pinVolts <= config.maxPinVolts &&
                  reading.value >= config.minValue && reading.value <= config.maxValue;
  if (config.rejectRails && (pinVolts <= 0.001 || pinVolts >= 3.299)) reading.valid = false;
  return reading;
}

inline Reading calibratedReading(const BoardConfig& board, const AnalogConfig& input, double pinVolts, uint32_t now) {
  return calibratedReading(input, pinVolts, now, usesExtendedFlowZeroRange(board, input));
}

}  // namespace basu
