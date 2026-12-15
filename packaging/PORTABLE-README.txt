Membrane Control 0.1.31 for Windows x64

Developed for membrane research in Dr. Onita Basu's lab at Carleton University.

Connect the rig

1. Open Membrane Control from the Start menu. For the portable edition,
   extract the ZIP first, then open MembraneControl-0.1.31-windows-x64.exe.
2. The app looks for the paired ESP32 at startup. Open Connections and
   settings to check its status. Connect the scale on its own port
   (usually COM6) when needed.
3. With reviewed hardware and a lab-approved sequence, choose the preset on
   Dashboard and click Start run.
4. Click Stop run, then Export CSV to save the results.
5. Open Run history to find earlier runs and Export selected run.

Find saved programs

Open Sequence editor and click Refresh presets. The app checks the presets
folder beside the EXE and these folders for the current Windows account.

  %LOCALAPPDATA%\BasuMembraneControl\presets
  %USERPROFILE%\Documents\ChatGPT\water-ba\membrane-control-0130\presets
  %USERPROFILE%\Documents\ChatGPT\water-ba\basu-membrane-control\presets

Use Import JSON to select a file elsewhere, including a run's metadata JSON.
Review valve states, duration and flow targets before starting. Older steps
with a positive pump percentage need a flow target in mL/min.

Installation and data

You do not need to install Python or LabVIEW. The app includes its libraries.
Device drivers, when needed, come separately from the device manufacturer.

Setup leaves the controller firmware and existing pairing unchanged. For a
new connection, use Pair Bluetooth controller. For a missing USB controller
port, use USB driver help. Both shortcuts are optional and run separately.

Recorded runs stay in %LOCALAPPDATA%\BasuMembraneControl. Back up that folder
and keep important CSV files when updating the app. Runs never resume just
because the app or computer restarts.
