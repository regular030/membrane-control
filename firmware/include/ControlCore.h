#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <optional>
#include <string>

namespace basu {

constexpr std::size_t kValveCount = 7;
// Legacy wire slots follow physical valve labels. The rig has no V6.
constexpr std::size_t kValve6Slot = 5;
constexpr std::size_t kManualValveCount = 6;
constexpr std::array<std::size_t, kManualValveCount> kManualValveSlots{{0, 1, 2, 3, 4, 6}};
constexpr std::array<int, kManualValveCount> kManualValveIds{{1, 2, 3, 4, 5, 7}};
inline bool manualValveSlotAllowed(std::size_t slot) {
  return std::find(kManualValveSlots.begin(), kManualValveSlots.end(), slot) != kManualValveSlots.end();
}
constexpr std::size_t kMaxSteps = 32;
constexpr std::size_t kMaxLineBytes = 8192;
constexpr uint32_t kHeartbeatTimeoutMs = 3000;
constexpr uint32_t kTelemetryIntervalMs = 250;
constexpr uint32_t kNativeAdcSampleIntervalMs = 100;
constexpr uint32_t kMaxPressureStartupMs = 10000;
constexpr double kMaxTotalSeconds = 604800.0;
constexpr double kMaxFlowTargetMlMin = 105.0;
constexpr double kFlowToleranceMlMin = 0.5;
constexpr uint32_t kFlowAdjustmentIntervalMs = 1500;
constexpr uint32_t kFlowStableMs = 3000;
constexpr uint32_t kMaxFlowSettlingWaitMs = 240000;
constexpr uint32_t kFlowFirstResponseTimeoutMs = 40000;
constexpr uint32_t kFlowNoResponseMs = 20000;
constexpr double kFlowProportionalGain = 0.08;
constexpr double kFlowIntegralGain = 0.07;
constexpr double kFlowApproachMultiplier = 4.0;
constexpr double kLowFlowTargetMaxMlMin = 25.0;
constexpr uint32_t kLowFlowStartupIntervalMs = 4000;
constexpr uint32_t kLowFlowResponseDelayMs = 8000;
constexpr uint32_t kLowFlowAdjustmentIntervalMs = 10000;

struct Outputs {
  std::array<bool, kValveCount> valves{};
  double pumpPercent = 0;
  bool operator==(const Outputs& other) const {
    return valves == other.valves && pumpPercent == other.pumpPercent;
  }
  bool operator!=(const Outputs& other) const { return !(*this == other); }
};

struct SequencePumpPath {
  std::array<bool, kValveCount> valves;
  double maxPercent;
};

struct PumpOperatingLimits {
  double maxPercent = 100;
  std::optional<std::array<bool, kValveCount>> requiredValves;
  std::array<std::optional<SequencePumpPath>, 2> sequencePumpPaths{};
};

inline const SequencePumpPath* sequencePumpPath(const Outputs& outputs, const PumpOperatingLimits& limits) {
  for (const auto& path : limits.sequencePumpPaths)
    if (path && path->valves == outputs.valves) return &*path;
  return nullptr;
}

inline const char* pumpOutputLimitError(const Outputs& outputs, const PumpOperatingLimits& limits,
                                        bool allowSequencePaths = false) {
  if (outputs.pumpPercent > limits.maxPercent) return "pump_percent_exceeds_profile_limit";
  if (outputs.pumpPercent > 0 && limits.requiredValves && outputs.valves != *limits.requiredValves) {
    if (const auto* path = allowSequencePaths ? sequencePumpPath(outputs, limits) : nullptr)
      return outputs.pumpPercent <= path->maxPercent ? nullptr : "pump_percent_exceeds_profile_limit";
    return "pump_valve_path_mismatch";
  }
  return nullptr;
}

struct Step {
  std::string name;
  double durationSeconds = 0;
  Outputs outputs;
  std::optional<double> flowTargetMlMin;
};

struct Recipe {
  uint32_t schemaVersion = 1;
  std::string name;
  std::string description;
  bool hardwareApproved = false;
  uint16_t repeat = 1;
  double sampleIntervalSeconds = 1;
  bool requireBalance = false;
  bool simulationOnly = false;
  std::array<Step, kMaxSteps> steps;
  std::size_t stepCount = 0;
};

inline bool validOutputs(const Outputs& outputs) {
  return std::isfinite(outputs.pumpPercent) && outputs.pumpPercent >= 0 &&
         outputs.pumpPercent <= 100;
}

inline const char* validateRecipe(const Recipe& recipe, bool valve6Absent = false,
                                  const PumpOperatingLimits& pumpLimits = {}, bool allowSequencePaths = false) {
  if (recipe.schemaVersion != 1) return "unsupported recipe schema_version";
  if (recipe.name.empty() || recipe.name.size() > 80) return "recipe name must contain 1-80 bytes";
  if (recipe.description.size() > 1000) return "recipe description exceeds 1000 bytes";
  if (recipe.stepCount == 0 || recipe.stepCount > kMaxSteps) return "recipe must contain 1-32 steps";
  if (recipe.repeat < 1 || recipe.repeat > 100) return "repeat must be 1-100";
  if (!std::isfinite(recipe.sampleIntervalSeconds) || recipe.sampleIntervalSeconds < 0.1 ||
      recipe.sampleIntervalSeconds > 3600) return "sample_interval_s must be 0.1-3600";
  double total = 0;
  for (std::size_t i = 0; i < recipe.stepCount; ++i) {
    const auto& step = recipe.steps[i];
    if (step.name.empty() || step.name.size() > 80) return "step name must contain 1-80 bytes";
    if (!std::isfinite(step.durationSeconds) || step.durationSeconds < 0.1 ||
        step.durationSeconds > 86400) return "duration_s must be 0.1-86400";
    if (!validOutputs(step.outputs)) return "pump_percent must be finite and 0-100";
    if (step.flowTargetMlMin &&
        (!std::isfinite(*step.flowTargetMlMin) || *step.flowTargetMlMin < 0 ||
         *step.flowTargetMlMin > kMaxFlowTargetMlMin || step.outputs.pumpPercent != 0))
      return "invalid_flow_target";
    if (valve6Absent && step.outputs.valves[kValve6Slot]) return "V6 is not installed; its wire slot must remain false";
    Outputs checked = step.outputs;
    const bool regulating = step.flowTargetMlMin.value_or(0) > 0;
    if (regulating) {
      if (pumpLimits.maxPercent <= 0) return "pump_percent_exceeds_profile_limit";
      const auto* path = allowSequencePaths ? sequencePumpPath(checked, pumpLimits) : nullptr;
      checked.pumpPercent = std::min(1.0, path ? path->maxPercent : pumpLimits.maxPercent);
    }
    if (const char* error = pumpOutputLimitError(checked, pumpLimits, regulating && allowSequencePaths)) return error;
    total += step.durationSeconds;
  }
  if (!std::isfinite(total) || total * recipe.repeat > kMaxTotalSeconds)
    return "repeated recipe exceeds 604800 seconds";
  return nullptr;
}

struct Reading {
  double value = 0;
  bool valid = false;
  uint32_t acquiredMs = 0;
  bool fresh(uint32_t now, uint32_t maxAge) const {
    return valid && std::isfinite(value) && static_cast<uint32_t>(now - acquiredMs) <= maxAge;
  }
};

struct Measurements {
  Reading pressure;
  Reading flow;
  Reading pumpFeedback;
  bool pressureBelowAdcRange = false;
};

struct SafetyConfig {
  bool simulation = true;
  bool hardwareReady = false;
  bool valveControlReady = false;
  bool safeProfileVerified = false;
  double pressureLimitPsi = NAN;
  uint32_t sensorMaxAgeMs = 1000;
  std::array<bool, kValveCount> safeValves{};
  bool valve6Absent = false;
  PumpOperatingLimits pumpLimits;
  uint32_t pressureStartupMs = 0;
  bool flowControlEnabled = false;
  bool commissionedFlowSequences = false;
  bool autoApproveValidatedPrograms = false;
};

enum class State { Idle, Running, Manual, ManualValves, Fault };

inline const char* stateName(State state) {
  switch (state) {
    case State::Running: return "running";
    case State::Manual: return "manual";
    case State::ManualValves: return "manual_valves";
    case State::Fault: return "fault";
    default: return "idle";
  }
}

// Portable state machine. GPIO, serial and clock sources are deliberately outside it.
class Controller {
 public:
  explicit Controller(SafetyConfig safety = {}) : safety_(safety) { resetOutputs(); }

  const char* load(const Recipe& candidate) {
    if (state_ != State::Idle) return "recipe can only be replaced while idle";
    if (const char* error = validateRecipe(candidate, safety_.valve6Absent, safety_.pumpLimits,
                                          commissionedFlowSequencesAvailable())) return error;
    if (!safety_.flowControlEnabled && std::any_of(candidate.steps.begin(),
        candidate.steps.begin() + candidate.stepCount, [](const Step& step) { return step.flowTargetMlMin.has_value(); }))
      return "flow_control_unavailable";
    recipe_ = candidate;  // Commit only after every field/step has passed validation.
    loaded_ = true;
    return nullptr;
  }

  const char* start(uint32_t now) {
    if (state_ != State::Idle) return "start requires idle state";
    if (!loaded_) return "no recipe loaded";
    if (!safety_.simulation) {
      if (recipe_.simulationOnly) return "recipe is simulation only";
      const bool commissionedFlowSequence = commissionedFlowSequencesAvailable() &&
          std::all_of(recipe_.steps.begin(), recipe_.steps.begin() + recipe_.stepCount,
              [](const Step& step) { return step.flowTargetMlMin.has_value(); });
      if (!recipe_.hardwareApproved && !commissionedFlowSequence && !validatedProgramsAutoApproved())
        return "recipe is not hardware approved";
    }
    if (const char* error = readiness(now)) return error;
    if (!safety_.simulation && !measurements_.flow.fresh(now, safety_.sensorMaxAgeMs) &&
        std::any_of(recipe_.steps.begin(), recipe_.steps.begin() + recipe_.stepCount,
            [](const Step& step) { return step.flowTargetMlMin.value_or(0) > 0; }))
      return "flow_invalid_or_stale";
    valveOnlyOutputs_ = false;
    state_ = State::Running;
    stepIndex_ = 0;
    cycle_ = 1;
    stepStartedMs_ = now;
    lastHeartbeatMs_ = now;
    enterStep(now, 0);
    return nullptr;
  }

  const char* manual(const Outputs& requested, uint32_t now, bool allowPressureStartup = false) {
    const bool valveHandoff = state_ == State::ManualValves && manualPumpProfile();
    if (valveHandoff) {
      tick(now);
      if (state_ == State::Fault) return fault_.c_str();
    } else if (state_ != State::Idle && state_ != State::Manual) {
      return "manual control requires idle or manual state";
    }
    if (!validOutputs(requested)) return "pump_percent must be finite and 0-100";
    if (safety_.valve6Absent && requested.valves[kValve6Slot]) return "V6 is not installed; its wire slot must remain false";
    if (const char* error = pumpOutputLimitError(requested, safety_.pumpLimits)) return error;
    if (valveHandoff && (outputs_.valves != *safety_.pumpLimits.requiredValves || requested.valves != outputs_.valves))
      return "pump_valve_path_mismatch";
    if (pressureStartup_) return "pressure_startup_in_progress";
    const bool pressureStartup = allowPressureStartup && requested.pumpPercent > 0 && canStartWithLowPressure(now);
    if (const char* error = readiness(now, pressureStartup)) return error;
    if (pressureStartup) pressureStartup_.emplace();
    valveOnlyOutputs_ = false;
    if (state_ == State::Idle) lastHeartbeatMs_ = now;
    state_ = State::Manual;
    stepIndex_ = -1;
    cycle_ = 0;
    outputs_ = requested;
    return nullptr;
  }

  const char* manualValves(const std::array<bool, kValveCount>& valves, uint32_t now) {
    if (state_ == State::ManualValves) tick(now);
    if (state_ != State::Idle && state_ != State::ManualValves)
      return "stop before switching to valve-only manual control";
    if (!safety_.simulation && !safety_.valveControlReady) return "valve_control_not_ready";
    for (std::size_t index = 0; index < kValveCount; ++index)
      if (!manualValveSlotAllowed(index) && valves[index]) return "V6 is not installed; its wire slot must remain false";
    if (state_ == State::Idle) lastHeartbeatMs_ = now;
    state_ = State::ManualValves;
    valveOnlyOutputs_ = true;
    stepIndex_ = -1;
    cycle_ = 0;
    outputs_.valves = valves;
    outputs_.pumpPercent = 0;
    return nullptr;
  }

  void onHello() {
    // A new client cannot inherit an old valve-only session by supplying HBs.
    if (state_ == State::ManualValves) stop();
  }

  void endControlSession() {
    stop();
    loaded_ = false;
    cycle_ = 0;
  }

  // A stop never clears a latched fault and is valid in every state.
  void stop() {
    resetOutputs();
    stepIndex_ = -1;
    if (state_ != State::Fault) state_ = State::Idle;
  }

  void latchFault(const std::string& reason) {
    if (fault_.empty()) fault_ = reason;
    state_ = State::Fault;
    resetOutputs();
    stepIndex_ = -1;
  }

  const char* clearFault() {
    if (active()) return "stop before clearing a fault";
    fault_.clear();
    state_ = State::Idle;
    stepIndex_ = -1;
    resetOutputs();
    return nullptr;
  }

  void heartbeat(uint32_t now) {
    if (state_ == State::ManualValves) tick(now);
    lastHeartbeatMs_ = now;
  }
  void setMeasurements(const Measurements& readings) { measurements_ = readings; }
  void setHardwareReady(bool ready) { safety_.hardwareReady = ready; }
  void setValveControlReady(bool ready) { safety_.valveControlReady = ready; }
  void notePumpRunCommanded(uint32_t now) {
    if (pressureStartup_ && !pressureStartup_->runCommandedMs) pressureStartup_->runCommandedMs = now;
    if (flowTarget().value_or(0) > 0 && !flowRunCommanded_) {
      flowRunCommanded_ = true;
      flowLastResponseMs_ = now;
      lastFlowAdjustmentMs_ = now;
      lastFlowEvaluationMs_ = now;
    }
  }

  void tick(uint32_t now) {
    if (!active()) return;
    // Unsigned differences remain correct across millis() rollover.
    if (static_cast<uint32_t>(now - lastHeartbeatMs_) >= kHeartbeatTimeoutMs) {
      latchFault("heartbeat_timeout");
      return;
    }
    if (state_ == State::ManualValves) {
      if (!safety_.simulation && !safety_.valveControlReady) latchFault("valve_control_not_ready");
      return;  // Pump is zero; physical pressure/pump readiness applies to other modes.
    }
    if (!safety_.simulation) {
      if (const char* error = readiness(now, pressureStartup_.has_value())) {
        latchFault(error);
        return;
      }
      if (pressureStartup_) {
        const auto runCommandedMs = pressureStartup_->runCommandedMs;
        if (runCommandedMs && static_cast<uint32_t>(now - *runCommandedMs) >= safety_.pressureStartupMs) {
          latchFault("pressure_startup_timeout");
          return;
        }
        if (measurements_.pressure.fresh(now, safety_.sensorMaxAgeMs)) pressureStartup_.reset();
      }
    }
    if (state_ != State::Running) return;
    // Bound loop by recipe limits; no blocking delay() or desktop-timed sequencing.
    while (state_ == State::Running) {
      const uint32_t durationMs = stepDurationMs(stepIndex_);
      if (flowSettling_ || static_cast<uint32_t>(now - stepStartedMs_) < durationMs) break;
      stepStartedMs_ += durationMs;
      const double previousTarget = flowTarget().value_or(0);
      ++stepIndex_;
      if (stepIndex_ >= static_cast<int>(recipe_.stepCount)) {
        if (cycle_ >= recipe_.repeat) {
          stop();
          break;
        }
        ++cycle_;
        stepIndex_ = 0;
      }
      enterStep(now, previousTarget);
    }
    if (const double target = flowTarget().value_or(0); target > 0) adjustFlow(target, now);
  }

  bool active() const { return state_ == State::Running || state_ == State::Manual || state_ == State::ManualValves; }
  State state() const { return state_; }
  const Outputs& outputs() const { return outputs_; }
  const Measurements& measurements() const { return measurements_; }
  const std::string& fault() const { return fault_; }
  const Recipe& recipe() const { return recipe_; }
  bool recipeLoaded() const { return loaded_; }
  bool simulation() const { return safety_.simulation; }
  bool hardwareVerified() const { return !safety_.simulation && safety_.hardwareReady && safety_.safeProfileVerified; }
  bool flowControlAvailable() const { return safety_.flowControlEnabled && (safety_.simulation || hardwareVerified()); }
  bool commissionedFlowSequencesAvailable() const {
    return safety_.commissionedFlowSequences && flowControlAvailable() && manualPumpProfile();
  }
  bool validatedProgramsAutoApproved() const {
    return safety_.autoApproveValidatedPrograms && commissionedFlowSequencesAvailable();
  }
  std::optional<double> flowTarget() const {
    return state_ == State::Running ? recipe_.steps[stepIndex_].flowTargetMlMin : std::nullopt;
  }
  bool sequencePumpPathsAvailable() const {
    return flowTarget().value_or(0) > 0 && commissionedFlowSequencesAvailable();
  }
  bool flowSettling() const { return state_ == State::Running && flowSettling_; }
  bool takeFlowAdjustment() {
    const bool pending = flowAdjustmentPending_;
    flowAdjustmentPending_ = false;
    return pending;
  }
  const PumpOperatingLimits* manualPumpProfile() const {
    const auto& limits = safety_.pumpLimits;
    return hardwareVerified() && limits.requiredValves && limits.maxPercent > 0 ? &limits : nullptr;
  }
  uint32_t manualPressureStartupMs() const {
    return manualPumpProfile() && safety_.pressureStartupMs <= kMaxPressureStartupMs ? safety_.pressureStartupMs : 0;
  }
  const char* manualPressureStartupStatus(uint32_t now) const {
    if (pressureStartup_) return "active";
    return canStartWithLowPressure(now) ? "available" : nullptr;
  }
  int stepIndex() const { return stepIndex_; }
  uint16_t cycle() const { return cycle_; }
  uint32_t sensorMaxAgeMs() const { return safety_.sensorMaxAgeMs; }
  double remainingSeconds(uint32_t now) const {
    if (state_ != State::Running || stepIndex_ < 0) return 0;
    const uint32_t duration = stepDurationMs(stepIndex_);
    if (flowSettling_) return duration / 1000.0;
    const uint32_t elapsed = now - stepStartedMs_;
    return elapsed >= duration ? 0 : static_cast<double>(duration - elapsed) / 1000.0;
  }

 private:
  struct PressureStartup {
    std::optional<uint32_t> runCommandedMs;
  };

  void enterStep(uint32_t now, double previousTarget) {
    const auto& step = recipe_.steps[stepIndex_];
    const double target = step.flowTargetMlMin.value_or(0);
    const bool regulating = target > 0;
    const bool keepCommand = previousTarget > 0 && regulating && outputs_.valves == step.outputs.valves;
    if (keepCommand && target == previousTarget) return;
    const double previousCommand = outputs_.pumpPercent;
    outputs_ = step.outputs;
    flowAdjustmentPending_ = false;
    flowSettling_ = regulating;
    flowSettlingStartedMs_ = now;
    flowStableSinceMs_.reset();
    flowReachedTargetBand_ = false;
    previousFlowError_.reset();
    if (keepCommand) {
      outputs_.pumpPercent = previousCommand;
      return;
    }
    flowRunCommanded_ = safety_.simulation;
    flowHasResponded_ = false;
    flowLastResponseMs_ = now;
    lastFlowAdjustmentMs_ = now;
    lastFlowEvaluationMs_ = now;
    if (regulating) outputs_.pumpPercent = std::min(1.0, activePumpLimit());
  }

  double activePumpLimit() const {
    if (const auto* path = sequencePumpPathsAvailable() ? sequencePumpPath(outputs_, safety_.pumpLimits) : nullptr)
      return path->maxPercent;
    return safety_.pumpLimits.maxPercent;
  }

  void adjustFlow(double target, uint32_t now) {
    const auto& flow = measurements_.flow;
    if (!flow.fresh(now, safety_.sensorMaxAgeMs)) {
      if (!safety_.simulation) latchFault("flow_invalid_or_stale");
      return;
    }
    const uint32_t sinceAdjustment = now - lastFlowAdjustmentMs_;
    const uint32_t sampleAge = now - flow.acquiredMs;
    const bool sampledAfterAdjustment = sampleAge < sinceAdjustment;
    if (flowRunCommanded_ && sampledAfterAdjustment && flow.value > 0.1) {
      flowHasResponded_ = true;
      flowLastResponseMs_ = flow.acquiredMs;
    }
    if (target <= kFlowToleranceMlMin) flowLastResponseMs_ = now;
    const uint32_t responseTimeout = flowHasResponded_ ? kFlowNoResponseMs : kFlowFirstResponseTimeoutMs;
    if (!safety_.simulation && flowRunCommanded_ && now - flowLastResponseMs_ >= responseTimeout) {
      latchFault("flow_not_responding");
      return;
    }
    if (flowSettling_ && now - flowSettlingStartedMs_ >= kMaxFlowSettlingWaitMs) {
      if (!flowRunCommanded_) {
        latchFault("pump_run_not_commanded");
        return;
      }
      flowSettling_ = false;
      stepStartedMs_ = now;
    }
    // At low speed, a fresh reading can still reflect the previous pump command.
    if (!flowRunCommanded_ || !sampledAfterAdjustment) return;
    const bool lowFlow = target <= kLowFlowTargetMaxMlMin;
    const bool lowFlowResponding = lowFlow && flowHasResponded_;
    if (lowFlowResponding && sinceAdjustment - sampleAge < kLowFlowResponseDelayMs) return;
    if (flowSettling_ && sampleAge > now - flowSettlingStartedMs_) return;
    const double error = target - flow.value;
    const bool inBand = std::abs(error) <= kFlowToleranceMlMin;
    if (error <= kFlowToleranceMlMin) flowReachedTargetBand_ = true;
    if (!inBand) flowStableSinceMs_.reset();
    if (flowSettling_ && inBand) {
      if (!flowStableSinceMs_) flowStableSinceMs_ = flow.acquiredMs;
      if (flow.acquiredMs - *flowStableSinceMs_ >= kFlowStableMs) {
        flowSettling_ = false;
        stepStartedMs_ = now;
      }
    }
    uint32_t adjustmentIntervalMs = kFlowAdjustmentIntervalMs;
    if (lowFlow) adjustmentIntervalMs = lowFlowResponding ? kLowFlowAdjustmentIntervalMs : kLowFlowStartupIntervalMs;
    const uint32_t sinceEvaluation = now - lastFlowEvaluationMs_;
    if (sinceEvaluation < adjustmentIntervalMs || sampleAge >= sinceEvaluation) return;
    lastFlowEvaluationMs_ = now;
    const double errorChange = error - previousFlowError_.value_or(error);
    previousFlowError_ = error;
    if (inBand) return;

    // Use smaller, slower corrections as soon as a low-flow step has primed.
    const double sampleSeconds = adjustmentIntervalMs / 1000.0;
    const double proportionalGain = lowFlow ? 0.225 : kFlowProportionalGain;
    const double integralGain = lowFlow ? 0.015 : kFlowIntegralGain;
    const double approachMultiplier = lowFlow ? 2.0 : kFlowApproachMultiplier;
    const double maximumTrim = lowFlow ? 0.4 : 1.0;
    const double integratedError = integralGain * sampleSeconds * error;
    const double direction = std::copysign(1.0, error);
    // Let the trend cancel a trim when flow is already closing the gap.
    const double adjustment = !flowReachedTargetBand_ && !lowFlowResponding
        ? std::min(approachMultiplier, approachMultiplier * integratedError)
        : direction * std::clamp(direction * (proportionalGain * errorChange + integratedError), 0.0, maximumTrim);
    const double maximum = activePumpLimit();
    const double minimum = std::min(0.1, maximum);
    const double next = std::clamp(outputs_.pumpPercent + adjustment, minimum, maximum);
    if (next == outputs_.pumpPercent) return;
    flowAdjustmentPending_ = true;
    lastFlowAdjustmentMs_ = now;
    outputs_.pumpPercent = next;
  }

  bool freshLowPressure(uint32_t now) const {
    return measurements_.pressureBelowAdcRange && !measurements_.pressure.valid &&
        static_cast<uint32_t>(now - measurements_.pressure.acquiredMs) <= 2 * kNativeAdcSampleIntervalMs;
  }
  bool canStartWithLowPressure(uint32_t now) const {
    return manualPressureStartupMs() && freshLowPressure(now) &&
        (state_ == State::Idle || (state_ == State::ManualValves && outputs_.valves == *safety_.pumpLimits.requiredValves));
  }
  const char* readiness(uint32_t now, bool allowLowPressure = false) const {
    if (safety_.simulation) return nullptr;
    if (!safety_.hardwareReady) return "hardware_not_verified";
    if (!safety_.safeProfileVerified || !std::isfinite(safety_.pressureLimitPsi) ||
        safety_.pressureLimitPsi <= 0 || safety_.sensorMaxAgeMs == 0)
      return "safe_profile_not_verified";
    if (!measurements_.pressure.fresh(now, safety_.sensorMaxAgeMs))
      return allowLowPressure && freshLowPressure(now) ? nullptr : "pressure_invalid_or_stale";
    if (measurements_.pressure.value > safety_.pressureLimitPsi) return "pressure_limit_exceeded";
    return nullptr;
  }
  uint32_t stepDurationMs(int index) const {
    // Round configured durations upward to the millisecond clock resolution.
    return std::max<uint32_t>(1, static_cast<uint32_t>(std::ceil(recipe_.steps[index].durationSeconds * 1000.0)));
  }
  void resetOutputs() {
    pressureStartup_.reset();
    flowRunCommanded_ = false;
    flowHasResponded_ = false;
    flowReachedTargetBand_ = false;
    flowAdjustmentPending_ = false;
    flowSettling_ = false;
    flowStableSinceMs_.reset();
    if (valveOnlyOutputs_) outputs_.valves.fill(false);
    else outputs_.valves = safety_.safeValves;
    outputs_.pumpPercent = 0;
  }

  SafetyConfig safety_;
  State state_ = State::Idle;
  Outputs outputs_;
  Measurements measurements_;
  Recipe recipe_;
  bool loaded_ = false;
  int stepIndex_ = -1;
  uint16_t cycle_ = 0;
  uint32_t stepStartedMs_ = 0;
  uint32_t lastHeartbeatMs_ = 0;
  uint32_t lastFlowAdjustmentMs_ = 0;
  uint32_t lastFlowEvaluationMs_ = 0;
  uint32_t flowLastResponseMs_ = 0;
  uint32_t flowSettlingStartedMs_ = 0;
  std::optional<uint32_t> flowStableSinceMs_;
  std::optional<double> previousFlowError_;
  bool flowRunCommanded_ = false;
  bool flowHasResponded_ = false;
  bool flowReachedTargetBand_ = false;
  bool flowAdjustmentPending_ = false;
  bool flowSettling_ = false;
  std::optional<PressureStartup> pressureStartup_;
  std::string fault_;
  bool valveOnlyOutputs_ = false;
};

}  // namespace basu
