#include <unity.h>
#include <cstring>
#include <limits>
#include "BoardConfig.h"
#include "JsonRecipe.h"
#include "Hardware.h"

using namespace basu;

void setUp() {}
void tearDown() {}

Recipe exampleRecipe() {
  Recipe recipe;
  recipe.name = "Bench sequence";
  recipe.description = "No legacy process assumptions";
  recipe.stepCount = 2;
  recipe.steps[0].name = "First";
  recipe.steps[0].durationSeconds = 0.5;
  recipe.steps[0].outputs.valves[0] = true;
  recipe.steps[0].outputs.pumpPercent = 10;
  recipe.steps[1].name = "Second";
  recipe.steps[1].durationSeconds = 0.25;
  recipe.steps[1].outputs.valves[1] = true;
  recipe.repeat = 2;
  return recipe;
}

void test_sequence_repeats_and_stops() {
  Controller controller;
  TEST_ASSERT_NULL(controller.load(exampleRecipe()));
  TEST_ASSERT_NULL(controller.start(100));
  TEST_ASSERT_EQUAL(1, controller.cycle());
  TEST_ASSERT_TRUE(controller.outputs().valves[0]);
  controller.heartbeat(500);
  controller.tick(600);
  TEST_ASSERT_EQUAL(1, controller.stepIndex());
  TEST_ASSERT_TRUE(controller.outputs().valves[1]);
  controller.tick(850);
  TEST_ASSERT_EQUAL(2, controller.cycle());
  TEST_ASSERT_EQUAL(0, controller.stepIndex());
  controller.tick(1600);
  TEST_ASSERT_EQUAL(static_cast<int>(State::Idle), static_cast<int>(controller.state()));
  TEST_ASSERT_EQUAL(-1, controller.stepIndex());
  TEST_ASSERT_EQUAL_DOUBLE(0, controller.outputs().pumpPercent);
  for (bool value : controller.outputs().valves) TEST_ASSERT_FALSE(value);
}

void test_invalid_recipe_is_atomic() {
  Controller controller;
  auto good = exampleRecipe();
  TEST_ASSERT_NULL(controller.load(good));
  auto bad = good;
  bad.name = "Must not replace";
  bad.steps[1].outputs.pumpPercent = NAN;
  TEST_ASSERT_NOT_NULL(controller.load(bad));
  TEST_ASSERT_EQUAL_STRING(good.name.c_str(), controller.recipe().name.c_str());
  bad = good;
  bad.repeat = 100;
  bad.steps[0].durationSeconds = 86400;
  TEST_ASSERT_NOT_NULL(validateRecipe(bad));
  bad = good;
  bad.sampleIntervalSeconds = 0.09;
  TEST_ASSERT_NOT_NULL(validateRecipe(bad));
  bad = good;
  bad.steps[0].durationSeconds = 0.099;
  TEST_ASSERT_NOT_NULL(validateRecipe(bad));
  bad.steps[0].durationSeconds = 0.1;
  TEST_ASSERT_NULL(validateRecipe(bad));
}

void test_active_recipe_replacement_and_manual_rejected() {
  Controller controller;
  TEST_ASSERT_NULL(controller.load(exampleRecipe()));
  TEST_ASSERT_NULL(controller.start(0));
  TEST_ASSERT_NOT_NULL(controller.load(exampleRecipe()));
  Outputs manual;
  manual.pumpPercent = 80;
  TEST_ASSERT_NOT_NULL(controller.manual(manual, 1));
  TEST_ASSERT_EQUAL_DOUBLE(10, controller.outputs().pumpPercent);
}

SafetyConfig physicalFlowSafety() {
  SafetyConfig safety;
  safety.simulation = false;
  safety.hardwareReady = true;
  safety.safeProfileVerified = true;
  safety.pressureLimitPsi = 80;
  safety.pumpLimits.maxPercent = 5;
  safety.pumpLimits.requiredValves = std::array<bool, kValveCount>{{true, false, true, false, false, false, false}};
  safety.flowControlEnabled = true;
  return safety;
}

Recipe flowRecipe(const SafetyConfig& safety) {
  auto recipe = exampleRecipe();
  recipe.hardwareApproved = true;
  recipe.repeat = 1;
  recipe.stepCount = 1;
  auto& step = recipe.steps[0];
  step.durationSeconds = 60;
  step.outputs = {*safety.pumpLimits.requiredValves, 0};
  step.flowTargetMlMin = 30;
  return recipe;
}

void test_commissioned_flow_sequences_skip_review_but_keep_physical_checks() {
  auto safety = physicalFlowSafety();
  auto recipe = flowRecipe(safety);
  recipe.hardwareApproved = false;
  Controller noncommissioned(safety);
  TEST_ASSERT_FALSE(noncommissioned.commissionedFlowSequencesAvailable());
  TEST_ASSERT_NULL(noncommissioned.load(recipe));
  TEST_ASSERT_EQUAL_STRING("recipe is not hardware approved", noncommissioned.start(0));

  safety.commissionedFlowSequences = true;
  Controller controller(safety);
  TEST_ASSERT_TRUE(controller.commissionedFlowSequencesAvailable());
  TEST_ASSERT_NULL(controller.load(recipe));
  TEST_ASSERT_EQUAL_STRING("pressure_invalid_or_stale", controller.start(0));
  Measurements measurements;
  measurements.pressure = {20, true, 0};
  controller.setMeasurements(measurements);
  TEST_ASSERT_EQUAL_STRING("flow_invalid_or_stale", controller.start(0));
  measurements.flow = {0, true, 0};
  controller.setMeasurements(measurements);
  TEST_ASSERT_NULL(controller.start(0));
  controller.stop();

  auto mixed = recipe;
  mixed.stepCount = 2;
  mixed.steps[1].outputs = {*safety.pumpLimits.requiredValves, 2};
  TEST_ASSERT_NULL(controller.load(mixed));
  TEST_ASSERT_EQUAL_STRING("recipe is not hardware approved", controller.start(0));
  mixed.steps[0].outputs = {*safety.pumpLimits.requiredValves, 2};
  mixed.steps[0].flowTargetMlMin.reset();
  TEST_ASSERT_NULL(controller.load(mixed));
  TEST_ASSERT_EQUAL_STRING("recipe is not hardware approved", controller.start(0));

  auto wrongPath = recipe;
  wrongPath.steps[0].outputs.valves[2] = false;
  TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", controller.load(wrongPath));
  controller.setHardwareReady(false);
  TEST_ASSERT_FALSE(controller.commissionedFlowSequencesAvailable());
}

void test_simulation_only_recipe_cannot_start_physical_flow() {
  auto safety = physicalFlowSafety();
  safety.commissionedFlowSequences = true;
  auto recipe = flowRecipe(safety);
  recipe.simulationOnly = true;
  Controller physical(safety);
  TEST_ASSERT_NULL(physical.load(recipe));
  TEST_ASSERT_EQUAL_STRING("recipe is simulation only", physical.start(0));
  TEST_ASSERT_TRUE(physical.outputs() == Outputs{});

  safety.simulation = true;
  Controller simulation(safety);
  TEST_ASSERT_FALSE(simulation.commissionedFlowSequencesAvailable());
  TEST_ASSERT_NULL(simulation.load(recipe));
  TEST_ASSERT_NULL(simulation.start(0));
}

void test_lab_auto_approval_keeps_valve_and_pressure_checks() {
  auto safety = physicalFlowSafety();
  safety.commissionedFlowSequences = true;
  safety.autoApproveValidatedPrograms = true;
  safety.valve6Absent = true;
  Controller controller(safety);
  TEST_ASSERT_TRUE(controller.validatedProgramsAutoApproved());

  auto recipe = flowRecipe(safety);
  recipe.hardwareApproved = false;
  auto& step = recipe.steps[0];
  step.flowTargetMlMin.reset();
  step.outputs = {{true, true, true, true, true, false, true}, 0};
  TEST_ASSERT_NULL(controller.load(recipe));
  TEST_ASSERT_EQUAL_STRING("pressure_invalid_or_stale", controller.start(0));

  Measurements measurements;
  measurements.pressure = {20, true, 0};
  controller.setMeasurements(measurements);
  TEST_ASSERT_NULL(controller.start(0));
  TEST_ASSERT_TRUE(controller.outputs() == step.outputs);
  controller.stop();

  step.outputs.pumpPercent = 2;
  TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", controller.load(recipe));
  step.outputs = {*safety.pumpLimits.requiredValves, 2};
  TEST_ASSERT_NULL(controller.load(recipe));
  TEST_ASSERT_NULL(controller.start(0));
  controller.stop();

  step.outputs.valves[kValve6Slot] = true;
  TEST_ASSERT_NOT_NULL(controller.load(recipe));
  controller.setHardwareReady(false);
  TEST_ASSERT_FALSE(controller.validatedProgramsAutoApproved());
}

void test_flow_control_waits_for_run_and_uses_fresh_feedback_with_deadband() {
  auto safety = physicalFlowSafety();
  safety.pumpLimits.maxPercent = 50;
  const auto recipe = flowRecipe(safety);
  Controller unsupported;
  TEST_ASSERT_EQUAL_STRING("flow_control_unavailable", unsupported.load(recipe));
  Controller controller(safety);
  auto wrongValves = recipe;
  wrongValves.steps[0].outputs.valves[2] = false;
  TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", controller.load(wrongValves));
  TEST_ASSERT_NULL(controller.load(recipe));

  Measurements measurements;
  measurements.pressure = {20, true, 0};
  controller.setMeasurements(measurements);
  TEST_ASSERT_EQUAL_STRING("flow_invalid_or_stale", controller.start(0));
  measurements.flow = {10, true, 0};
  controller.setMeasurements(measurements);
  TEST_ASSERT_NULL(controller.start(0));
  const double initial = controller.outputs().pumpPercent;
  TEST_ASSERT_TRUE(initial > 0 && initial < safety.pumpLimits.maxPercent);
  auto tick = [&](uint32_t now, double flow) {
    measurements.pressure.acquiredMs = now;
    measurements.flow = {flow, true, now};
    controller.setMeasurements(measurements);
    controller.heartbeat(now);
    controller.tick(now);
  };

  const uint32_t runAt = kFlowAdjustmentIntervalMs;
  tick(runAt, 10);
  TEST_ASSERT_EQUAL_DOUBLE(initial, controller.outputs().pumpPercent);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  controller.notePumpRunCommanded(runAt);
  uint32_t now = runAt + kFlowAdjustmentIntervalMs;
  tick(now - 1, 10);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  tick(now, 5);
  const double increased = controller.outputs().pumpPercent;
  TEST_ASSERT_TRUE(increased - initial > 1.0 && increased - initial <= 4.0);
  TEST_ASSERT_TRUE(controller.takeFlowAdjustment());
  controller.tick(now);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());

  now += kFlowAdjustmentIntervalMs;
  tick(now, 30.25);
  TEST_ASSERT_EQUAL_DOUBLE(increased, controller.outputs().pumpPercent);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  now += kFlowAdjustmentIntervalMs;
  tick(now, 35);
  TEST_ASSERT_TRUE(controller.outputs().pumpPercent < increased);
  TEST_ASSERT_TRUE(controller.takeFlowAdjustment());

  now += safety.sensorMaxAgeMs + 1;
  measurements.pressure.acquiredMs = now;
  controller.setMeasurements(measurements);
  controller.heartbeat(now);
  controller.tick(now);
  TEST_ASSERT_EQUAL_STRING("flow_invalid_or_stale", controller.fault().c_str());
  TEST_ASSERT_TRUE(controller.outputs() == Outputs{});
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
}

void tickWithFlow(Controller& controller, uint32_t now, double flow) {
  Measurements measurements;
  measurements.pressure = {20, true, now};
  measurements.flow = {flow, true, now};
  controller.setMeasurements(measurements);
  controller.heartbeat(now);
  controller.tick(now);
}

void test_commissioned_sequence_paths_are_flow_only_and_cap_pump_speed() {
  auto safety = physicalFlowSafety();
  safety.valve6Absent = true;
  safety.pumpLimits.maxPercent = 100;
  const SequencePumpPath cip{{true, true, false, false, false, false, false}, 50};
  const SequencePumpPath backwash{{false, false, false, true, true, false, false}, 50};
  safety.pumpLimits.sequencePumpPaths = {{cip, backwash}};

  for (const auto& path : {cip, backwash}) {
    auto recipe = flowRecipe(safety);
    recipe.hardwareApproved = false;
    recipe.steps[0].outputs.valves = path.valves;
    recipe.steps[0].flowTargetMlMin = 60;
    Controller uncommissioned(safety);
    TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", uncommissioned.load(recipe));

    auto commissioned = safety;
    commissioned.commissionedFlowSequences = true;
    Controller controller(commissioned);
    tickWithFlow(controller, 0, 2);
    TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", controller.manual({path.valves, 25}, 0));

    auto fixed = recipe;
    fixed.hardwareApproved = true;
    fixed.steps[0].flowTargetMlMin.reset();
    fixed.steps[0].outputs.pumpPercent = 25;
    TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", controller.load(fixed));
    auto unlisted = recipe;
    unlisted.steps[0].outputs.valves[2] = true;
    TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", controller.load(unlisted));

    TEST_ASSERT_NULL(controller.load(recipe));
    TEST_ASSERT_NULL(controller.start(0));
    TEST_ASSERT_TRUE(controller.sequencePumpPathsAvailable());
    tickWithFlow(controller, 1500, 2);
    controller.notePumpRunCommanded(1500);
    for (uint32_t now = 2500; now <= 32500; now += 1000) {
      tickWithFlow(controller, now, 2);
      TEST_ASSERT_TRUE(controller.state() == State::Running);
      TEST_ASSERT_TRUE(controller.outputs().pumpPercent <= path.maxPercent);
      TEST_ASSERT_TRUE(controller.outputs().valves == path.valves);
    }
    TEST_ASSERT_EQUAL_DOUBLE(50, controller.outputs().pumpPercent);
    controller.stop();
    TEST_ASSERT_FALSE(controller.sequencePumpPathsAvailable());
    TEST_ASSERT_TRUE(controller.outputs() == Outputs{});
  }
}

void test_first_flow_has_forty_seconds_after_run_is_commanded() {
  const auto safety = physicalFlowSafety();
  Controller controller(safety);
  TEST_ASSERT_NULL(controller.load(flowRecipe(safety)));
  tickWithFlow(controller, 0, 0);
  TEST_ASSERT_NULL(controller.start(0));
  const uint32_t runAt = 1500;
  tickWithFlow(controller, runAt - 1, 10);  // Residual flow before RUN is not a pump response.
  TEST_ASSERT_TRUE(controller.state() == State::Running);
  controller.notePumpRunCommanded(runAt);
  for (uint32_t elapsed = 1000; elapsed < 40000; elapsed += 1000) {
    tickWithFlow(controller, runAt + elapsed, 0);
    TEST_ASSERT_TRUE(controller.state() == State::Running);
    TEST_ASSERT_TRUE(controller.outputs().pumpPercent <= safety.pumpLimits.maxPercent);
  }
  tickWithFlow(controller, runAt + 39999, 0);
  TEST_ASSERT_TRUE(controller.state() == State::Running);
  tickWithFlow(controller, runAt + 40000, 0);
  TEST_ASSERT_EQUAL_STRING("flow_not_responding", controller.fault().c_str());
  TEST_ASSERT_TRUE(controller.outputs() == Outputs{});
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
}

void test_loss_after_a_flow_response_still_times_out_after_twenty_seconds() {
  const auto safety = physicalFlowSafety();
  Controller controller(safety);
  TEST_ASSERT_NULL(controller.load(flowRecipe(safety)));
  tickWithFlow(controller, 0, 0);
  TEST_ASSERT_NULL(controller.start(0));
  tickWithFlow(controller, 1500, 0);
  controller.notePumpRunCommanded(1500);
  const uint32_t responseAt = 2500;
  tickWithFlow(controller, responseAt, 5);
  for (uint32_t elapsed = 1000; elapsed < 20000; elapsed += 1000)
    tickWithFlow(controller, responseAt + elapsed, 0);
  tickWithFlow(controller, responseAt + 19999, 0);
  TEST_ASSERT_TRUE(controller.state() == State::Running);
  tickWithFlow(controller, responseAt + 20000, 0);
  TEST_ASSERT_EQUAL_STRING("flow_not_responding", controller.fault().c_str());
  TEST_ASSERT_TRUE(controller.outputs() == Outputs{});
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
}

void test_flow_startup_ramp_switches_to_cautious_trims_after_crossing_target() {
  auto safety = physicalFlowSafety();
  safety.pumpLimits.maxPercent = 50;
  Controller controller(safety);
  TEST_ASSERT_NULL(controller.load(flowRecipe(safety)));
  tickWithFlow(controller, 0, 0);
  TEST_ASSERT_NULL(controller.start(0));
  uint32_t now = 1500;
  tickWithFlow(controller, now, 0);
  controller.notePumpRunCommanded(now);
  const double initial = controller.outputs().pumpPercent;
  tickWithFlow(controller, now += kFlowAdjustmentIntervalMs, 0);
  TEST_ASSERT_TRUE(controller.outputs().pumpPercent - initial > 1.0);
  tickWithFlow(controller, now += kFlowAdjustmentIntervalMs, 0);
  const double ramped = controller.outputs().pumpPercent;

  tickWithFlow(controller, now += kFlowAdjustmentIntervalMs, 80);
  const double firstDecrease = controller.outputs().pumpPercent;
  TEST_ASSERT_TRUE(firstDecrease < ramped && ramped - firstDecrease <= 1.0);
  // The falling measurement is already approaching the band, so wait for the response.
  tickWithFlow(controller, now += kFlowAdjustmentIntervalMs, 31);
  TEST_ASSERT_EQUAL_DOUBLE(firstDecrease, controller.outputs().pumpPercent);

  tickWithFlow(controller, now += kFlowAdjustmentIntervalMs, 0);
  const double increase = controller.outputs().pumpPercent - firstDecrease;
  TEST_ASSERT_TRUE(increase > 0 && increase <= 1.0);
}

void test_flow_step_countdown_waits_for_continuous_settling_and_keeps_regulating() {
  const auto safety = physicalFlowSafety();
  auto recipe = flowRecipe(safety);
  recipe.steps[0].durationSeconds = 6;
  Controller controller(safety);
  TEST_ASSERT_NULL(controller.load(recipe));
  tickWithFlow(controller, 0, 30);
  TEST_ASSERT_NULL(controller.start(0));

  tickWithFlow(controller, 1500, 30);
  controller.notePumpRunCommanded(1500);
  for (uint32_t now : {1600U, 2400U, 3200U}) tickWithFlow(controller, now, 30.25);
  tickWithFlow(controller, 4000, 29);
  tickWithFlow(controller, 4160, 30.25);
  tickWithFlow(controller, 4350, 28);  // Break the band before another PWM trim is permitted.
  for (uint32_t now : {4500U, 5000U, 5500U, 6000U, 6500U, 7000U, 7499U}) {
    tickWithFlow(controller, now, 30.25);
    TEST_ASSERT_TRUE(controller.flowSettling());
    TEST_ASSERT_EQUAL_DOUBLE(6, controller.remainingSeconds(now));
  }

  tickWithFlow(controller, 7500, 30.25);
  TEST_ASSERT_FALSE(controller.flowSettling());
  tickWithFlow(controller, 8000, 30.25);
  TEST_ASSERT_EQUAL_DOUBLE(5.5, controller.remainingSeconds(8000));
  const double beforeCorrection = controller.outputs().pumpPercent;
  controller.takeFlowAdjustment();
  tickWithFlow(controller, 9500, 35);
  TEST_ASSERT_TRUE(controller.takeFlowAdjustment());
  TEST_ASSERT_TRUE(controller.outputs().pumpPercent < beforeCorrection);
  TEST_ASSERT_EQUAL_DOUBLE(4, controller.remainingSeconds(9500));

  for (uint32_t now : {10500U, 11500U, 12500U, 13499U}) tickWithFlow(controller, now, 30);
  TEST_ASSERT_TRUE(controller.state() == State::Running);
  tickWithFlow(controller, 13500, 30);
  TEST_ASSERT_TRUE(controller.state() == State::Idle);
  TEST_ASSERT_TRUE(controller.outputs() == Outputs{});
}

void test_low_flow_waits_for_the_process_and_limits_pwm_changes() {
  auto safety = physicalFlowSafety();
  safety.pumpLimits.maxPercent = 50;
  safety.sensorMaxAgeMs = 2500;  // Keep a pre-response sample fresh while testing the response bound.
  auto recipe = flowRecipe(safety);
  recipe.steps[0].flowTargetMlMin = 25;
  Controller controller(safety);
  TEST_ASSERT_NULL(controller.load(recipe));
  tickWithFlow(controller, 0, 0);
  TEST_ASSERT_NULL(controller.start(0));

  const uint32_t runAt = 1500;
  tickWithFlow(controller, runAt, 0);
  controller.notePumpRunCommanded(runAt);
  const double initial = controller.outputs().pumpPercent;
  auto tickWithSampleTime = [&](uint32_t now, uint32_t acquiredMs, double flow) {
    Measurements measurements;
    measurements.pressure = {20, true, now};
    measurements.flow = {flow, true, acquiredMs};
    controller.setMeasurements(measurements);
    controller.heartbeat(now);
    controller.tick(now);
  };

  tickWithFlow(controller, runAt + kLowFlowStartupIntervalMs - 1, 0);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  const uint32_t firstTrimAt = runAt + kLowFlowStartupIntervalMs;
  TEST_ASSERT_EQUAL_DOUBLE(initial, controller.outputs().pumpPercent);
  tickWithFlow(controller, firstTrimAt, 0);
  TEST_ASSERT_TRUE(controller.takeFlowAdjustment());
  TEST_ASSERT_DOUBLE_WITHIN(1e-9, initial + 2, controller.outputs().pumpPercent);

  tickWithFlow(controller, firstTrimAt + kLowFlowStartupIntervalMs, 31);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  const uint32_t secondTrimAt = firstTrimAt + kLowFlowAdjustmentIntervalMs;
  const uint32_t responseAt = firstTrimAt + kLowFlowResponseDelayMs;
  tickWithSampleTime(secondTrimAt - 1, responseAt, 31);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  tickWithSampleTime(secondTrimAt, responseAt - 1, 31);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  tickWithSampleTime(secondTrimAt, responseAt, 31);
  TEST_ASSERT_TRUE(controller.takeFlowAdjustment());
  TEST_ASSERT_DOUBLE_WITHIN(1e-9, initial + 1.6, controller.outputs().pumpPercent);

  const uint32_t waitAt = secondTrimAt + kLowFlowAdjustmentIntervalMs;
  tickWithFlow(controller, waitAt, 25.8);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  tickWithFlow(controller, waitAt + 1, 25.8);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  tickWithFlow(controller, waitAt + kLowFlowAdjustmentIntervalMs, 25.8);
  TEST_ASSERT_TRUE(controller.takeFlowAdjustment());
  TEST_ASSERT_DOUBLE_WITHIN(1e-9, initial + 1.48, controller.outputs().pumpPercent);
}

void test_consecutive_identical_regulated_steps_keep_settling_qualification() {
  const auto safety = physicalFlowSafety();
  auto recipe = flowRecipe(safety);
  recipe.stepCount = 3;
  recipe.steps[0].durationSeconds = 2;
  recipe.steps[1] = recipe.steps[0];
  recipe.steps[1].name = "Same target and valves";
  recipe.steps[2] = recipe.steps[0];
  recipe.steps[2].name = "New target";
  recipe.steps[2].flowTargetMlMin = 32;
  Controller controller(safety);
  TEST_ASSERT_NULL(controller.load(recipe));
  tickWithFlow(controller, 0, 0);
  TEST_ASSERT_NULL(controller.start(0));
  tickWithFlow(controller, 1500, 0);
  controller.notePumpRunCommanded(1500);
  const double initial = controller.outputs().pumpPercent;
  tickWithFlow(controller, 3000, 0);
  TEST_ASSERT_TRUE(controller.takeFlowAdjustment());
  const double qualifiedCommand = controller.outputs().pumpPercent;
  TEST_ASSERT_TRUE(qualifiedCommand > initial);

  for (uint32_t now : {3500U, 4500U, 5500U, 6500U}) tickWithFlow(controller, now, 30);
  TEST_ASSERT_FALSE(controller.flowSettling());
  TEST_ASSERT_EQUAL(0, controller.stepIndex());
  tickWithFlow(controller, 7500, 30);
  tickWithFlow(controller, 8500, 30);
  TEST_ASSERT_EQUAL(1, controller.stepIndex());
  TEST_ASSERT_FALSE(controller.flowSettling());
  TEST_ASSERT_EQUAL_DOUBLE(qualifiedCommand, controller.outputs().pumpPercent);
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
  tickWithFlow(controller, 9000, 30);
  TEST_ASSERT_EQUAL_DOUBLE(1.5, controller.remainingSeconds(9000));

  tickWithFlow(controller, 10000, 30);
  tickWithFlow(controller, 10500, 30);
  TEST_ASSERT_EQUAL(2, controller.stepIndex());
  TEST_ASSERT_TRUE(controller.flowSettling());
  TEST_ASSERT_EQUAL_DOUBLE(2, controller.remainingSeconds(10500));
}

void test_flow_hold_starts_after_maximum_wait_and_keeps_regulating() {
  const auto safety = physicalFlowSafety();
  auto recipe = flowRecipe(safety);
  recipe.steps[0].durationSeconds = 4;
  Controller controller(safety);
  TEST_ASSERT_NULL(controller.load(recipe));
  tickWithFlow(controller, 0, 10);
  TEST_ASSERT_NULL(controller.start(0));
  tickWithFlow(controller, 1500, 10);
  controller.notePumpRunCommanded(1500);

  for (uint32_t now = 2000; now < kMaxFlowSettlingWaitMs; now += 1000) {
    tickWithFlow(controller, now, 10);
    TEST_ASSERT_TRUE(controller.state() == State::Running);
    TEST_ASSERT_TRUE(controller.flowSettling());
    TEST_ASSERT_EQUAL_DOUBLE(4, controller.remainingSeconds(now));
    TEST_ASSERT_TRUE(controller.outputs().pumpPercent <= safety.pumpLimits.maxPercent);
  }
  tickWithFlow(controller, kMaxFlowSettlingWaitMs - 1, 10);
  TEST_ASSERT_TRUE(controller.flowSettling());
  tickWithFlow(controller, kMaxFlowSettlingWaitMs, 10);
  TEST_ASSERT_TRUE(controller.state() == State::Running);
  TEST_ASSERT_FALSE(controller.flowSettling());
  TEST_ASSERT_EQUAL_DOUBLE(4, controller.remainingSeconds(kMaxFlowSettlingWaitMs));
  const double beforeCorrection = controller.outputs().pumpPercent;
  controller.takeFlowAdjustment();
  tickWithFlow(controller, kMaxFlowSettlingWaitMs + 2000, 35);
  TEST_ASSERT_TRUE(controller.takeFlowAdjustment());
  TEST_ASSERT_TRUE(controller.outputs().pumpPercent < beforeCorrection);
  TEST_ASSERT_EQUAL_DOUBLE(2, controller.remainingSeconds(kMaxFlowSettlingWaitMs + 2000));
  tickWithFlow(controller, kMaxFlowSettlingWaitMs + 4000, 35);
  TEST_ASSERT_TRUE(controller.state() == State::Idle);
  TEST_ASSERT_TRUE(controller.outputs() == Outputs{});
}

void test_flow_hold_requires_the_pump_run_command() {
  const auto safety = physicalFlowSafety();
  Controller controller(safety);
  TEST_ASSERT_NULL(controller.load(flowRecipe(safety)));
  tickWithFlow(controller, 0, 30);
  TEST_ASSERT_NULL(controller.start(0));
  tickWithFlow(controller, kMaxFlowSettlingWaitMs, 30);
  TEST_ASSERT_TRUE(controller.state() == State::Fault);
  TEST_ASSERT_EQUAL_STRING("pump_run_not_commanded", controller.fault().c_str());
  TEST_ASSERT_TRUE(controller.outputs() == Outputs{});
  TEST_ASSERT_FALSE(controller.takeFlowAdjustment());
}

void test_profile_limits_cover_manual_and_every_recipe_step() {
  SafetyConfig safety;
  safety.simulation = false;
  safety.hardwareReady = true;
  safety.safeProfileVerified = true;
  safety.pressureLimitPsi = 80;
  safety.pumpLimits.maxPercent = 50;
  const std::array<bool, kValveCount> requiredValves{{true, false, true, false, false, false, false}};
  safety.pumpLimits.requiredValves = requiredValves;
  Controller controller(safety);
  const Outputs allowed{requiredValves, 50};
  Outputs tooFast = allowed;
  tooFast.pumpPercent = 50.01;
  Outputs missingValve = allowed;
  missingValve.valves[2] = false;
  Outputs extraValve = allowed;
  extraValve.valves[3] = true;
  TEST_ASSERT_EQUAL_STRING("pump_percent_exceeds_profile_limit", controller.manual(tooFast, 0));
  TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", controller.manual(missingValve, 0));
  TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", controller.manual(extraValve, 0));
  TEST_ASSERT_EQUAL_STRING("pressure_invalid_or_stale", controller.manual(allowed, 0));

  Measurements measurements;
  measurements.pressure = {80, true, 0};
  controller.setMeasurements(measurements);
  TEST_ASSERT_NULL(controller.manual(allowed, 0));
  TEST_ASSERT_EQUAL_DOUBLE(50, controller.outputs().pumpPercent);
  measurements.pressure = {80.01, true, 100};
  controller.setMeasurements(measurements);
  controller.tick(100);
  TEST_ASSERT_EQUAL_STRING("pressure_limit_exceeded", controller.fault().c_str());
  TEST_ASSERT_EQUAL_DOUBLE(0, controller.outputs().pumpPercent);
  TEST_ASSERT_NULL(controller.clearFault());

  auto recipe = exampleRecipe();
  recipe.hardwareApproved = true;
  recipe.steps[0].outputs = {extraValve.valves, 0};
  recipe.steps[1].outputs = tooFast;
  TEST_ASSERT_EQUAL_STRING("pump_percent_exceeds_profile_limit", controller.load(recipe));
  recipe.steps[1].outputs = missingValve;
  TEST_ASSERT_EQUAL_STRING("pump_valve_path_mismatch", controller.load(recipe));
  recipe.steps[1].outputs = allowed;
  TEST_ASSERT_NULL(controller.load(recipe));
  TEST_ASSERT_EQUAL_STRING("pressure_invalid_or_stale", controller.start(1200));
  measurements.pressure = {70, true, 1200};
  controller.setMeasurements(measurements);
  TEST_ASSERT_NULL(controller.start(1200));
  TEST_ASSERT_EQUAL_DOUBLE(0, controller.outputs().pumpPercent);
  TEST_ASSERT_TRUE(controller.outputs().valves[3]);
  controller.tick(1700);
  TEST_ASSERT_TRUE(controller.outputs() == allowed);
  controller.stop();
  TEST_ASSERT_TRUE(controller.outputs() == Outputs{});
}

void test_low_pressure_manual_start_preserves_cutoff_and_restores_strict_readiness() {
  SafetyConfig safety;
  safety.simulation = false;
  safety.hardwareReady = true;
  safety.safeProfileVerified = true;
  safety.pressureLimitPsi = 80;
  safety.pressureStartupMs = 10000;
  safety.pumpLimits.requiredValves = std::array<bool, kValveCount>{{true, false, true, false, false, false, false}};
  const Outputs pumping{*safety.pumpLimits.requiredValves, 30};
  for (double firstPressure : {20.0, 81.0}) {
    Controller controller(safety);
    Measurements low;
    low.pressure.acquiredMs = 100;
    low.pressureBelowAdcRange = true;
    controller.setMeasurements(low);

    auto recipe = exampleRecipe();
    recipe.hardwareApproved = true;
    recipe.steps[0].outputs = pumping;
    recipe.stepCount = 1;
    TEST_ASSERT_NULL(controller.load(recipe));
    TEST_ASSERT_EQUAL_STRING("pressure_invalid_or_stale", controller.start(100));
    TEST_ASSERT_NULL(controller.manual(pumping, 100, true));

    Measurements measured;
    measured.pressure = {firstPressure, true, 200};
    controller.setMeasurements(measured);
    controller.tick(200);
    if (firstPressure > safety.pressureLimitPsi) {
      TEST_ASSERT_EQUAL_STRING("pressure_limit_exceeded", controller.fault().c_str());
    } else {
      TEST_ASSERT_TRUE(controller.state() == State::Manual);
      TEST_ASSERT_NULL(controller.manualPressureStartupStatus(200));
      low.pressure.acquiredMs = 300;
      controller.setMeasurements(low);
      controller.tick(300);
      TEST_ASSERT_EQUAL_STRING("pressure_invalid_or_stale", controller.fault().c_str());
    }
    TEST_ASSERT_EQUAL_DOUBLE(0, controller.outputs().pumpPercent);
  }
}

void test_timeout_latches_and_stop_does_not_clear() {
  Controller controller;
  Outputs manual;
  manual.valves[3] = true;
  manual.pumpPercent = 30;
  TEST_ASSERT_NULL(controller.manual(manual, 100));
  controller.tick(3099);
  TEST_ASSERT_TRUE(controller.active());
  controller.tick(3100);
  TEST_ASSERT_EQUAL_STRING("heartbeat_timeout", controller.fault().c_str());
  TEST_ASSERT_EQUAL_DOUBLE(0, controller.outputs().pumpPercent);
  controller.heartbeat(3101);
  controller.stop();
  TEST_ASSERT_EQUAL(static_cast<int>(State::Fault), static_cast<int>(controller.state()));
  TEST_ASSERT_NOT_NULL(controller.manual(manual, 3102));
  TEST_ASSERT_NULL(controller.clearFault());
  TEST_ASSERT_FALSE(controller.active());
  TEST_ASSERT_TRUE(controller.fault().empty());
}

void test_timer_wraparound() {
  Controller controller;
  auto recipe = exampleRecipe();
  recipe.repeat = 1;
  TEST_ASSERT_NULL(controller.load(recipe));
  const uint32_t start = UINT32_MAX - 200;
  TEST_ASSERT_NULL(controller.start(start));
  controller.tick(static_cast<uint32_t>(start + 500));
  TEST_ASSERT_EQUAL(1, controller.stepIndex());
  controller.heartbeat(static_cast<uint32_t>(start + 600));
  controller.tick(static_cast<uint32_t>(start + 750));
  TEST_ASSERT_FALSE(controller.active());
}

void test_physical_commissioning_and_pressure_guards() {
  SafetyConfig safety;
  safety.simulation = false;
  Controller unverified(safety);
  auto recipe = exampleRecipe();
  recipe.hardwareApproved = true;
  TEST_ASSERT_NULL(unverified.load(recipe));
  TEST_ASSERT_EQUAL_STRING("hardware_not_verified", unverified.start(0));
  safety.hardwareReady = true;
  safety.safeProfileVerified = true;
  safety.pressureLimitPsi = 25;
  safety.safeValves[6] = true;
  Controller controller(safety);
  TEST_ASSERT_NULL(controller.load(recipe));
  TEST_ASSERT_EQUAL_STRING("pressure_invalid_or_stale", controller.start(0));
  Measurements measurements;
  measurements.pressure = {5, true, 0};
  controller.setMeasurements(measurements);
  TEST_ASSERT_NULL(controller.start(0));
  measurements.pressure = {26, true, 100};
  controller.setMeasurements(measurements);
  controller.tick(100);
  TEST_ASSERT_EQUAL_STRING("pressure_limit_exceeded", controller.fault().c_str());
  TEST_ASSERT_TRUE(controller.outputs().valves[6]);
  TEST_ASSERT_EQUAL_DOUBLE(0, controller.outputs().pumpPercent);
}

void test_physical_stale_sensor_and_recipe_approval() {
  SafetyConfig safety;
  safety.simulation = false;
  safety.hardwareReady = true;
  safety.safeProfileVerified = true;
  safety.pressureLimitPsi = 25;
  Controller controller(safety);
  auto recipe = exampleRecipe();
  TEST_ASSERT_NULL(controller.load(recipe));
  TEST_ASSERT_EQUAL_STRING("recipe is not hardware approved", controller.start(0));
  recipe.hardwareApproved = true;
  recipe.steps[0].durationSeconds = 10;
  TEST_ASSERT_NULL(controller.load(recipe));
  Measurements measurements;
  measurements.pressure = {5, true, 0};
  controller.setMeasurements(measurements);
  TEST_ASSERT_NULL(controller.start(0));
  controller.heartbeat(1000);
  controller.tick(1001);
  TEST_ASSERT_EQUAL_STRING("pressure_invalid_or_stale", controller.fault().c_str());
}

void test_config_rejects_unverified_defaults_and_conflicts() {
  BoardConfig config;
  TEST_ASSERT_NOT_NULL(validateBoardConfig(config));
  config.verifiedBoardConfig = true;
  config.safeProfileVerified = true;
  config.pressureLimitPsi = 20;
  config.gp8403InterfaceVerified = true;
  config.pumpContactPin = 4;
  config.i2cSdaPin = 21;
  config.i2cSclPin = 22;
  config.shiftDataPin = 16;
  config.shiftClockPin = 17;
  config.shiftLatchPin = 18;
  config.shiftOePin = 19;
  config.valveBits = {{0, 1, 2, 3, 4, 5, 6}};
  config.pressure.source = AnalogSource::Ads1115;
  config.pressure.adsChannel = 0;
  config.pressure.calibrationVerified = true;
  TEST_ASSERT_NULL(validateBoardConfig(config));
  config.shiftLatchPin = config.i2cSdaPin;
  TEST_ASSERT_NOT_NULL(validateBoardConfig(config));
}

void test_shift_polarity_and_untouched_channels() {
  BoardConfig config;
  config.valveBits = {{0, 2, 4, 6, 8, 10, 12}};
  config.shiftUnusedLevels = 0x8000;
  config.valveActiveHigh[1] = false;
  Outputs outputs;
  outputs.valves[0] = true;
  TEST_ASSERT_EQUAL_HEX16(0x8005, shiftLevels(config, outputs));
  outputs.valves[1] = true;
  TEST_ASSERT_EQUAL_HEX16(0x8001, shiftLevels(config, outputs));
}

void test_calibration_and_input_rail_rejection() {
  AnalogConfig config;
  config.calibrationVerified = true;
  config.unitsPerVolt = 40;
  config.offset = -2;
  config.minValue = 0;
  config.maxValue = 100;
  auto reading = calibratedReading(config, 1.0, 20);
  TEST_ASSERT_TRUE(reading.valid);
  TEST_ASSERT_EQUAL_DOUBLE(38, reading.value);
  TEST_ASSERT_FALSE(calibratedReading(config, 5.0, 20).valid);
  TEST_ASSERT_FALSE(calibratedReading(config, 0, 20).valid);
  TEST_ASSERT_FALSE(calibratedReading(config, NAN, 20).valid);
}

void test_json_wrong_types_and_trailing_data_rejected() {
  JsonDocument document;
  const char* valid = "{\"v\":1,\"id\":1,\"cmd\":\"hello\"} \r";
  TEST_ASSERT_NULL(decodeObject(valid, std::strlen(valid), document));
  const char* trailing = "{\"v\":1}junk";
  TEST_ASSERT_NOT_NULL(decodeObject(trailing, std::strlen(trailing), document));
  const char* nested = "{\"x\":[[[[[[[[[[[1]]]]]]]]]]]}";
  TEST_ASSERT_NOT_NULL(decodeObject(nested, std::strlen(nested), document));
  const char* outputs = "{\"valves\":[true,false,false,false,false,false,1],\"pump_percent\":20}";
  TEST_ASSERT_NULL(decodeObject(outputs, std::strlen(outputs), document));
  Outputs destination;
  destination.pumpPercent = 7;
  TEST_ASSERT_NOT_NULL(parseOutputs(document["valves"], document["pump_percent"], destination));
  TEST_ASSERT_EQUAL_DOUBLE(7, destination.pumpPercent);
}

void test_recipe_json_validation_is_atomic() {
  const char* input = R"({"schema_version":1,"name":"JSON recipe","description":"test","hardware_approved":false,"repeat":1,"sample_interval_s":1.0,"require_balance":false,"steps":[{"name":"Observe","duration_s":1,"valves":[false,false,false,false,false,false,false],"pump_percent":0}]})";
  JsonDocument document;
  TEST_ASSERT_NULL(decodeObject(input, std::strlen(input), document));
  Recipe recipe;
  TEST_ASSERT_NULL(parseRecipe(document.as<JsonVariantConst>(), recipe));
  TEST_ASSERT_EQUAL_STRING("JSON recipe", recipe.name.c_str());
  TEST_ASSERT_FALSE(recipe.simulationOnly);
  document["simulation_only"] = true;
  TEST_ASSERT_NULL(parseRecipe(document.as<JsonVariantConst>(), recipe));
  TEST_ASSERT_TRUE(recipe.simulationOnly);
  document["simulation_only"] = 1;
  TEST_ASSERT_EQUAL_STRING("simulation_only must be a boolean", parseRecipe(document.as<JsonVariantConst>(), recipe));
  document["simulation_only"] = nullptr;
  TEST_ASSERT_EQUAL_STRING("simulation_only must be a boolean", parseRecipe(document.as<JsonVariantConst>(), recipe));
  TEST_ASSERT_TRUE(recipe.simulationOnly);
  document["simulation_only"] = false;
  document["steps"][0]["pump_percent"] = "90";
  TEST_ASSERT_NOT_NULL(parseRecipe(document.as<JsonVariantConst>(), recipe));
  TEST_ASSERT_EQUAL_DOUBLE(0, recipe.steps[0].outputs.pumpPercent);
  document["steps"][0]["pump_percent"] = 0;
  document["schema_version"] = true;
  TEST_ASSERT_NOT_NULL(parseRecipe(document.as<JsonVariantConst>(), recipe));
}

void test_recipe_json_requires_exactly_one_typed_pump_control_field() {
  const char* input = R"({"schema_version":1,"name":"Flow recipe","description":"test","hardware_approved":true,"repeat":1,"sample_interval_s":1.0,"require_balance":false,"steps":[{"name":"Regulate","duration_s":60,"valves":[true,false,true,false,false,false,false],"flow_target_ml_min":20.5}]})";
  JsonDocument document;
  TEST_ASSERT_NULL(decodeObject(input, std::strlen(input), document));
  Recipe recipe;
  TEST_ASSERT_NULL(parseRecipe(document.as<JsonVariantConst>(), recipe));
  TEST_ASSERT_TRUE(recipe.steps[0].flowTargetMlMin.has_value());
  TEST_ASSERT_EQUAL_DOUBLE(20.5, *recipe.steps[0].flowTargetMlMin);
  TEST_ASSERT_EQUAL_DOUBLE(0, recipe.steps[0].outputs.pumpPercent);

  auto step = document["steps"][0].as<JsonObject>();
  step["flow_target_ml_min"] = "20.5";
  TEST_ASSERT_EQUAL_STRING("invalid_flow_target", parseRecipe(document.as<JsonVariantConst>(), recipe));
  step["flow_target_ml_min"] = true;
  TEST_ASSERT_EQUAL_STRING("invalid_flow_target", parseRecipe(document.as<JsonVariantConst>(), recipe));
  step["flow_target_ml_min"] = 19.5;
  step["pump_percent"] = 0;
  TEST_ASSERT_EQUAL_STRING("invalid_flow_target", parseRecipe(document.as<JsonVariantConst>(), recipe));
  TEST_ASSERT_EQUAL_DOUBLE(20.5, *recipe.steps[0].flowTargetMlMin);
  step.remove("flow_target_ml_min");
  TEST_ASSERT_NULL(parseRecipe(document.as<JsonVariantConst>(), recipe));
  TEST_ASSERT_FALSE(recipe.steps[0].flowTargetMlMin.has_value());
}

void test_protocol_envelope_rejects_boolean_versions_and_ids() {
  JsonDocument document;
  document["v"] = true;
  document["id"] = 1;
  document["cmd"] = "heartbeat";
  uint32_t id = 0;
  std::string command;
  TEST_ASSERT_NOT_NULL(parseEnvelope(document.as<JsonVariantConst>(), id, command));
  document["v"] = 1;
  document["id"] = true;
  TEST_ASSERT_NOT_NULL(parseEnvelope(document.as<JsonVariantConst>(), id, command));
  document["id"] = 2;
  TEST_ASSERT_NULL(parseEnvelope(document.as<JsonVariantConst>(), id, command));
  TEST_ASSERT_EQUAL(2, id);
}

void test_json_rejects_embedded_nul_and_malformed_unicode() {
  JsonDocument document;
  const char* invalid[] = {
    R"({"v":1,"id":1,"cmd":"stop\u0000junk"})",
    R"({"cmd":"\ud800"})", R"({"cmd":"\udc00"})",
    R"({"cmd":"\ud800x"})", R"({"cmd":"\ud800\u0041"})",
    "{\"cmd\":\"raw\nline\"}", "{\"cmd\":\"\xc0\xaf\"}",
    "{\"cmd\":\"\xed\xa0\x80\"}", "{\"cmd\":\"\xf4\x90\x80\x80\"}",
    "{'cmd':'stop'}", "{cmd:\"stop\"}",
    R"({"id":+1})", R"({"id":01})", R"({"id":1.})",
    R"({"id":.1})", R"({"id":1e})", R"({"id":1,"id":})"
  };
  for (const char* input : invalid)
    TEST_ASSERT_NOT_NULL_MESSAGE(decodeObject(input, std::strlen(input), document), input);
}

void test_json_accepts_unicode_escapes_and_exact_frame_limits() {
  JsonDocument document;
  const char* valid[] = {
    R"({"text":"\ud83d\ude80 \u00e9 \n \t \\u0000","number":-1.25e+2,"ok":true,"none":null})",
    "{\"text\":\"\xc3\xa9 \xf0\x9f\x9a\x80\"}",
    R"({"x":[[[[[[[1]]]]]]]})"
  };
  for (const char* input : valid)
    TEST_ASSERT_NULL_MESSAGE(decodeObject(input, std::strlen(input), document), input);
  std::string frame = "{}";
  frame.resize(kMaxLineBytes, ' ');
  TEST_ASSERT_NULL(decodeObject(frame.data(), frame.size(), document));
  frame.push_back(' ');
  TEST_ASSERT_NOT_NULL(decodeObject(frame.data(), frame.size(), document));
  const char* tooDeep = R"({"x":[[[[[[[[1]]]]]]]]})";
  TEST_ASSERT_NOT_NULL(decodeObject(tooDeep, std::strlen(tooDeep), document));
}

BoardConfig mockedPhysicalProfile() {
  // Test fixture only, never a production pin map.
  BoardConfig config;
  config.verifiedBoardConfig = true;
  config.safeProfileVerified = true;
  config.pressureLimitPsi = 20;
  config.gp8403InterfaceVerified = true;
  config.relayKind = RelayKind::DirectGpio;
  config.valvePins = {{13, 14, 16, 17, 18, 19, 23}};
  config.pumpContactPin = 4;
  config.i2cSdaPin = 21;
  config.i2cSclPin = 22;
  config.pressure.source = AnalogSource::Ads1115;
  config.pressure.adsChannel = 0;
  config.pressure.calibrationVerified = true;
  return config;
}

void test_dry_run_never_accesses_gpio_or_i2c() {
  fake::resetGpio();
  Wire.reset();
  Hardware hardware(BoardConfig{}, true);
  TEST_ASSERT_TRUE(hardware.begin());
  Outputs outputs;
  outputs.valves[0] = true;
  outputs.pumpPercent = 100;
  TEST_ASSERT_TRUE(hardware.apply(outputs));
  hardware.sample(1000);
  hardware.safeStop();
  TEST_ASSERT_EQUAL(0, fake::gpioCalls);
  TEST_ASSERT_EQUAL(0, Wire.beginCount);
  TEST_ASSERT_EQUAL(0, Wire.transactionCount);
}

void test_unverified_physical_profile_never_accesses_gpio_or_i2c() {
  fake::resetGpio();
  Wire.reset();
  Hardware hardware(BoardConfig{}, false);
  TEST_ASSERT_FALSE(hardware.begin());
  hardware.safeStop();
  TEST_ASSERT_EQUAL(0, fake::gpioCalls);
  TEST_ASSERT_EQUAL(0, Wire.beginCount);
  TEST_ASSERT_EQUAL(0, Wire.transactionCount);
}

void test_dac_failure_restores_valves_after_first_actuation_attempt() {
  fake::resetGpio();
  Wire.reset();
  const BoardConfig config = mockedPhysicalProfile();
  Hardware hardware(config, false);
  TEST_ASSERT_TRUE(hardware.begin());
  Outputs outputs;
  outputs.valves[0] = true;
  outputs.pumpPercent = 30;
  Wire.failNext = true;
  TEST_ASSERT_FALSE(hardware.apply(outputs));
  TEST_ASSERT_FALSE(hardware.ready());
  TEST_ASSERT_EQUAL(LOW, fake::levels[config.pumpContactPin]);
  for (int pin : config.valvePins) TEST_ASSERT_EQUAL(LOW, fake::levels[pin]);
}

int main(int, char**) {
  UNITY_BEGIN();
  RUN_TEST(test_sequence_repeats_and_stops);
  RUN_TEST(test_invalid_recipe_is_atomic);
  RUN_TEST(test_active_recipe_replacement_and_manual_rejected);
  RUN_TEST(test_commissioned_flow_sequences_skip_review_but_keep_physical_checks);
  RUN_TEST(test_simulation_only_recipe_cannot_start_physical_flow);
  RUN_TEST(test_lab_auto_approval_keeps_valve_and_pressure_checks);
  RUN_TEST(test_flow_control_waits_for_run_and_uses_fresh_feedback_with_deadband);
  RUN_TEST(test_commissioned_sequence_paths_are_flow_only_and_cap_pump_speed);
  RUN_TEST(test_first_flow_has_forty_seconds_after_run_is_commanded);
  RUN_TEST(test_loss_after_a_flow_response_still_times_out_after_twenty_seconds);
  RUN_TEST(test_flow_startup_ramp_switches_to_cautious_trims_after_crossing_target);
  RUN_TEST(test_flow_step_countdown_waits_for_continuous_settling_and_keeps_regulating);
  RUN_TEST(test_low_flow_waits_for_the_process_and_limits_pwm_changes);
  RUN_TEST(test_consecutive_identical_regulated_steps_keep_settling_qualification);
  RUN_TEST(test_flow_hold_starts_after_maximum_wait_and_keeps_regulating);
  RUN_TEST(test_flow_hold_requires_the_pump_run_command);
  RUN_TEST(test_profile_limits_cover_manual_and_every_recipe_step);
  RUN_TEST(test_low_pressure_manual_start_preserves_cutoff_and_restores_strict_readiness);
  RUN_TEST(test_timeout_latches_and_stop_does_not_clear);
  RUN_TEST(test_timer_wraparound);
  RUN_TEST(test_physical_commissioning_and_pressure_guards);
  RUN_TEST(test_physical_stale_sensor_and_recipe_approval);
  RUN_TEST(test_config_rejects_unverified_defaults_and_conflicts);
  RUN_TEST(test_shift_polarity_and_untouched_channels);
  RUN_TEST(test_calibration_and_input_rail_rejection);
  RUN_TEST(test_json_wrong_types_and_trailing_data_rejected);
  RUN_TEST(test_recipe_json_validation_is_atomic);
  RUN_TEST(test_recipe_json_requires_exactly_one_typed_pump_control_field);
  RUN_TEST(test_protocol_envelope_rejects_boolean_versions_and_ids);
  RUN_TEST(test_json_rejects_embedded_nul_and_malformed_unicode);
  RUN_TEST(test_json_accepts_unicode_escapes_and_exact_frame_limits);
  RUN_TEST(test_dry_run_never_accesses_gpio_or_i2c);
  RUN_TEST(test_unverified_physical_profile_never_accesses_gpio_or_i2c);
  RUN_TEST(test_dac_failure_restores_valves_after_first_actuation_attempt);
  return UNITY_END();
}
