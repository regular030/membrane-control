@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "repo=%~dp0."
if not exist "%repo%\firmware\platformio.ini" set "repo=%USERPROFILE%\Documents\ChatGPT\water-ba\membrane-control-0130"
set "tools=%LOCALAPPDATA%\Programs\MembraneControl\tools"
if not exist "%tools%\.venv\Scripts\python.exe" set "tools=%USERPROFILE%\AppData\Local\Programs\MembraneControl\tools"
set "python=%tools%\.venv\Scripts\python.exe"
set "esptool=%tools%\platformio\packages\tool-esptoolpy\esptool.py"
set "build=%repo%\firmware\.pio\build\esp32-lab-rig-ads1115-io23"
set "image=%build%\firmware.bin"
set "log=%build%\usb-upload.log"
set "status=1"

if not exist "%image%" (
    echo No compiled IO23 image was found. Run Flash-Sequence-Flow-IO23.cmd to build it.
    goto finish
)
if not exist "%python%" (
    echo The installed Membrane Control Python runtime was not found.
    goto finish
)
if not exist "%esptool%" (
    echo The installed ESP32 upload tool was not found.
    goto finish
)
if /I "%~1"=="--check" (
    "%python%" -B "%esptool%" --chip esp32 image_info "%image%"
    exit /b
)

"%SystemRoot%\System32\pnputil.exe" /enum-devices /connected /class Ports | "%SystemRoot%\System32\findstr.exe" /I /C:"CP210x USB to UART Bridge (COM5)" >nul
if errorlevel 1 (
    echo The rig's USB adapter was not detected on COM5.
    goto finish
)
echo Uploading the compiled IO23 image to COM5 at 115200 baud.
echo The upload log will appear here when the command finishes.
"%python%" -B -u "%esptool%" --chip esp32 --port COM5 --baud 115200 --before default_reset --after hard_reset write_flash -z --flash_mode dio --flash_freq 40m --flash_size 4MB 0x10000 "%image%" >"%log%" 2>&1
set "status=%errorlevel%"
if exist "%log%" type "%log%"
echo Upload log saved at "%log%".
if "%status%"=="0" echo IO23 upload complete. Open Membrane Control and reconnect.

:finish
if /I not "%~1"=="--check" pause
exit /b %status%
