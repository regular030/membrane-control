# Use the app

New user? Follow [Start here](START-HERE.md) to connect the rig. For practice,
launch the executable with `--demo` to use generated readings and disabled
physical outputs.

## Run a demo and save its results

1. On **Dashboard**, choose a **Preset**: CIP, CWF or Fouling.
2. Click **Start run**. Watch the current step, readings and graphs.
3. Click **Stop run** when you are finished.
4. Click **Export CSV**, then choose a filename and folder.
5. To export an older run, open **Run history**, select its row and click
   **Export selected run**.

Demo results are practice data, not lab measurements. The presets are example
sequences, not approved copies of the old LabVIEW programs.

Readings save automatically during a run. Export, editing and connection
changes are unavailable while an operation is active. Click **Stop run** and
wait for the stopped state before exporting or changing the setup.

## Open programs saved on the lab PC

The Windows EXE reads these folders at startup and when you choose
**Sequence editor → Refresh presets**.

- `%LOCALAPPDATA%\BasuMembraneControl\presets` holds new saves by default.
- `%USERPROFILE%\Documents\ChatGPT\water-ba\membrane-control-0130\presets`
  holds the December Sequence Flow programs.
- The app also checks the same project path under `basu-membrane-control`
  and a `presets` folder beside the EXE.

Point to a menu item to see its file path. Different programs with the same
name appear separately. Identical copies share one entry. Use **Save as** with
a new name to keep both versions when editing an older copy. The app restores
the last applied non-demo sequence from `active-sequence.json` in the data folder.

Use **Import JSON** for other locations, including an exported
`*.metadata.json` file. Only the sequence is imported from run metadata.
For a file with several programs, choose the one you want. If a file is
skipped, check `%LOCALAPPDATA%\BasuMembraneControl\application.log`.
Preset files must contain valid version 1 sequences and fit within 64 KiB.
For older powered steps, point to **Set target** to see the original pump
percentage and enter a reviewed flow in mL/min before starting.

The Fouling sequence uses **V4 and V5** for backwash. When an older Fouling
or Backwash sequence uses V5/V7 or V6/V7, choose **Use V4 + V5 for backwash**
in the editor. Review the change and use **Save as** to keep the old file.
The connected controller must also report this valve combination.

## Understand the screen

Normal firmware **0.1.16** supports the six confirmed valves **V1-V5 and V7**,
mapped to relay bits **0, 1, 2, 3, 5, 6**. There is no V6; bit 4 stays unused.
Use their Dashboard ON/OFF buttons without sensors or a profile form. **Stop
valves** turns them all off; this mode commands pump zero. See
[normal valve controls](normal-valves.md) and [scale connection](scale-connection.md).

Resize the whole interface with **Ctrl + -** (smaller) or **Ctrl + +** / **Ctrl + =**
(larger). **Ctrl + 0** resets it to 100%. The percentage appears at the bottom
right. Zoom changes in 10% steps from 60% to 150%; each launch starts at 100%.

The **Device connections** panel on Dashboard shows what the app actually
knows. Hover over a status for more detail.

| Status | Meaning |
| --- | --- |
| Connected | The ESP32 is responding, or current scale data is arriving. |
| Connected (dry run) | A real ESP32 is responding, but its firmware is simulating readings and outputs. |
| Simulated | This device or reading is generated for practice. |
| Reading received | The controller supplied a valid value. Its accuracy still depends on wiring and calibration. |
| Not connected / No reading | A current usable response is missing. |
| Not monitored | The app has no sensor confirming actual valve movement or pump operation. |

A scale may provide real measurements while the ESP32 is in dry run. Read each
status separately. An old point left on a graph is not a new measurement.

If **Start run** is unavailable, read the reason and suggested next action on
Dashboard. A recipe-review checkbox cannot make an unverified controller ready.
Use **Start here** or the **Help** tab if you need the first-use instructions.

## Read the live runtime table

During a sequence, **Live readings** beneath the graphs adds one row whenever a
sample is recorded, using the sequence's **Record every** interval. It includes
the recorded timestamp, runtime, cycle/step, desired and measured flow, flow
estimated from the scale, pressure, flux, mass, pump command/feedback, the six
commanded valve states **V1-V5 and V7**, operating mode and device/fault status.

Missing measurements display **Unavailable**. Valve and pump commands do not
confirm actual movement. The table shows the latest 1,000 rows to keep memory
bounded during long operation; complete samples remain in the local run database
and CSV export. Turn off **Follow latest** to inspect earlier rows. A new run
starts a new table; the completed run's rows remain visible until then.

## Review or change a sequence

Open **Sequence editor**. Each row is one step with a duration, valve settings
and a pump setting. Check every row before applying changes. The recording
interval controls how often results are saved, not how quickly the controls
respond. All time fields show their units.

The six named valve settings are V1-V5 and V7. Saved arrays retain their seven
physical-number slots: absent V6 at index 5 stays false and V7 stays at index 6.
Do not shift V7 into V6 when correcting an old sequence.

**Apply sequence** uses your edited sequence. **Save as** asks for a name and
file location, then saves and applies that sequence as a custom preset.
**Import JSON** opens and applies a previously saved sequence. Check the
selected preset and the rows before starting it.

For a real experiment, use only the lab's approved sequence and measurement
settings. Membrane area affects flux; liquid density affects flow calculated
from the scale. Do not change these values just to make a graph look right.

## Control flow during a sequence

To set pump speed in mL/min, enter **Estimated pump flow** under **Pump settings**,
then click **Start pump** or **Apply speed**. The estimate uses the measured
  49 mL/min at 11% and is available up to 49 mL/min.

  In **Sequence editor**, enter a **Flow target (mL/min)** for each step. The
  updated controller uses the calibrated A1 flow sensor to adjust output toward
  the target within ±0.5 mL/min. The first approach can add up to four
  percentage points of pump command every 1.5 seconds. Once flow reaches or
  crosses the band, the controller makes smaller corrections toward the target.
  A positive step starts its hold timer after three seconds in range or after
  four minutes if the pump is running with valid flow feedback. The controller
  continues adjusting throughout the hold. The rig has 40 seconds from RUN to
  establish measurable flow and stops if it loses that flow for 20 seconds.
  At targets of 25 mL/min or less, the controller switches to smaller speed
  changes at least ten seconds apart once flow is detected. It can hold the
  pump speed if measured flow is already moving toward the target.
  Consecutive steps with the same positive target and valve positions keep
  regulating without repeating the settling period.
  Enter 0 for a pump-off step. For an older powered step,
  enter its intended flow target before starting. The commissioned lab firmware
  runs flow-only sequences with the verified valve path and fresh sensor data.
  Presets labeled Demo run with simulated devices.

  Fresh A1 readings from −0.100 V to 0 V display as 0 mL/min on the lab rig.
  The raw voltage remains visible for diagnosis.

  Use **Open presets folder** in the Sequence editor to find the JSON presets.
  The Sequence Flow launcher uses the project's `presets` folder. After copying
  a JSON preset there, click **Refresh presets** to update the menu.

Enter **Desired flow (mL/min)** on Dashboard and click **Apply target**. This
  sets the chart reference for fixed-speed steps. The same reference is
  available under **Reference flow** in **Sequence editor**. Custom presets
  retain both this reference and any per-step flow targets.

The flow graph shows **Measured flow** and a separate dashed **Desired flow**
  line. Recorded samples and exported CSV files include both values, the
  active step target, and whether the step is still settling. The target
is not substituted for a missing measurement. Older presets start with a target
of 0 mL/min, and older run samples export a blank target column.

This version does not automatically adjust the pump to reach that flow. Pump
output remains the configured percentage in each step or manual command until
the pump interface and flow-control calibration are verified. Stop the current
operation before changing the target.

## Try manual controls

With no sequence running, the normal physical valve buttons send V1-V5/V7
commands immediately. This valve-only mode needs no sensors or profile form,
keeps pump command zero, and leaves unused bits 4 and 7-15 off. **Stop valves**
turns all six off. These are coil commands, not measured valve positions.

With a commissioned controller, a current pressure reading and the approved
sequence applied, enter a positive percentage in **New pump setting** and
click **Start pump**. Use **Apply speed** to change that setting during manual
pump operation. **Commanded** shows the controller-confirmed percentage. **Stop pump** sends
the controller's stop command, which sets the pump to zero and restores the
configured safe valve positions. Stop the current manual mode before starting
a sequence or switching between valve-only and pump operation.

Pump settings reports the last commanded percentage, the controller's RUN
contact command and the drive's returned command voltage separately.
**Controller PWM** shows duty and frequency read from the ESP32 timer registers,
along with its configured output pin. It checks controller programming; it does
not measure the pin waveform, converter voltage or pump rotation. A
commissioned tach input supplies measured RPM. After Stop, a working tach
should report no pulses as the motor comes to rest. See the
[pump feedback wiring](../hardware/pump-interface.md#measure-motor-rotation).

## Use a commissioned rig

The person setting up the hardware must first verify the wiring, firmware,
calibration and operating limits. Connecting USB or selecting Hardware mode
is not that verification. See [installation](installation.md) for the USB steps
and the online [ESP32 setup guide](https://github.com/regular030/membrane-control/blob/main/firmware/README.md) for firmware work.

Before a physical run, confirm the correct instruments are connected, readings
are current, the approved preset is selected and the rig is ready for its liquid
paths. Valve indicators describe commands unless position feedback exists.

On a fault or disconnect, follow the lab's stop procedure and inspect the
message. Reconnecting USB must not restart the experiment. Restore a known rig
state before starting a new run. If the app is unresponsive, use the rig's
independent shutdown; the screen's Stop button is not an emergency-stop circuit.

## Keep your records

Recorded runs stay in `%LOCALAPPDATA%\BasuMembraneControl`. Back up this folder
and export important runs to CSV. Keep fault notes with the affected run and
record the software and calibration used for real measurements. Stop the run
and close the app before updating it or restarting the PC.
