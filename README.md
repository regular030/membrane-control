# Membrane Control

Developed for membrane research in **Dr. Onita Basu's lab at Carleton University**.

A Windows app for viewing membrane experiment readings, running valve/pump
sequences and saving results.

## Windows release

Download the [latest Windows release](https://github.com/regular030/membrane-control/releases/latest).
Choose **MembraneControl-Setup** to install the app or the standalone Windows x64
EXE to run it directly. Both use the physical controller. Neither flashes the ESP32.

1. Open **Connections and settings** to confirm the rig and scale ports.
2. Select the saved program, check the live sensor values and review the sequence before starting.
3. The backwash step in Fouling uses **V4 and V5**. Choose **Use V4 + V5 for backwash** when reviewing an older route.
4. Use **Run history** to export measurements and sequence metadata.

The [operator guide](docs/operator-guide.md) covers saved JSON locations, importing
older sequences and manual port selection. The [lab rig profile](docs/lab-rig-ads1115.md)
describes the hardware. Automated checks and engineering utilities are kept in the source tree only.

## Data and development

The local run database and settings stay in `%LOCALAPPDATA%\BasuMembraneControl`.
Back up this directory and keep important CSV exports when upgrading.

- [Source and Windows build](docs/development.md)
- [Architecture](docs/architecture.md) and [controller protocol](protocol/v1.md)
- [Scale connection](docs/scale-connection.md) and [serial recovery](docs/serial-recovery.md)
- [ESP32 firmware](firmware/README.md), [hardware](hardware/README.md) and [wiring](docs/ordered-parts-wiring.md)

Original lab attachments, credentials and recorded experiment data stay outside Git.
