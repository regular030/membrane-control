Membrane Control 0.1.31 includes the December 10 sequence editor, timed flow settling, balance recovery and support for existing lab presets.

Developed for **Dr. Onita Basu's lab at Carleton University**.

- Fouling backwash uses V4 and V5. Older V5/V7 and V6/V7 backwash steps can be updated in the editor without rewriting the original file.
- The Windows installer includes the live operator app, Bluetooth pairing and USB driver help. It runs offline and leaves existing controller firmware unchanged. Simulation and test tools are excluded from the release.
- The Windows app checks local app data, the December launcher folder and the presets folder beside the EXE. It keeps distinct same-name programs available.
- Import version 1 sequences, JSON collections or the sequence from an exported run. Review older percentage-based pump steps and enter their flow targets before starting.
- Use **Refresh presets** after adding files. Skipped files are logged in the operator data folder.
- Check controller compatibility, sensor readings and valve selections before a physical run. The EXE does not flash the controller.

[Operator guide](https://github.com/regular030/membrane-control/blob/main/docs/operator-guide.md)
