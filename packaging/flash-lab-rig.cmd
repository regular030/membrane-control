@echo off
setlocal EnableExtensions DisableDelayedExpansion
if not "%~1"=="23" if not "%~1"=="27" exit /b 2
set "pwm_pin=%~1"
set "status=1"
set "rig_drive="
set "sdk_drive="
set "tools=%LOCALAPPDATA%\Programs\MembraneControl\tools"
if not exist "%tools%\.venv\Scripts\python.exe" set "tools=%USERPROFILE%\AppData\Local\Programs\MembraneControl\tools"
for %%I in ("%~dp0..\firmware") do set "firmware=%%~fI"

if not exist "%firmware%\platformio.ini" (
    echo The firmware project was not found.
    goto finish
)
if not exist "%tools%\.venv\Scripts\python.exe" (
    echo The installed Membrane Control build tools were not found.
    goto finish
)
if not exist "%tools%\platformio\platforms\espressif32\platform.json" (
    echo The ESP32 platform was not found in the installed build tools.
    goto finish
)
if /I "%~2"=="--build-only" goto map_build_paths
"%SystemRoot%\System32\pnputil.exe" /enum-devices /connected /class Ports | "%SystemRoot%\System32\findstr.exe" /I /C:"CP210x USB to UART Bridge (COM5)" >nul
if errorlevel 1 (
    echo Connect the rig's ESP32 USB adapter on COM5 and try again.
    goto finish
)

:map_build_paths
rem Keep both roots short for the Windows Xtensa compiler and its subprocesses.
call :map_drive "%firmware%" rig_drive
call :map_drive "%tools%\platformio" sdk_drive
if not defined rig_drive goto no_drives
if not defined sdk_drive goto no_drives
set "PLATFORMIO_CORE_DIR=%sdk_drive%\"

if /I "%~2"=="--check" (
    echo IO%pwm_pin% project %rig_drive% and ESP32 SDK %sdk_drive% are ready. USB adapter is on COM5.
    set "status=0"
    goto finish
)

if /I "%~2"=="--build-only" (
    echo Building IO%pwm_pin% firmware.
    "%tools%\.venv\Scripts\python.exe" -B -m platformio --no-ansi run -d %rig_drive%\ -e esp32-lab-rig-ads1115-io%pwm_pin%
    goto build_status
)
echo Building IO%pwm_pin% firmware and uploading to the ESP32 on COM5.
"%tools%\.venv\Scripts\python.exe" -B -m platformio --no-ansi run -d %rig_drive%\ -e esp32-lab-rig-ads1115-io%pwm_pin% -t upload --upload-port COM5
:build_status
set "status=%errorlevel%"
goto finish

:no_drives
echo Two temporary drive letters could not be assigned.
goto finish

:map_drive
for %%D in (Z Y X W V U T S R Q P O N M L K J I H G F E D) do if not defined %2 (
    "%SystemRoot%\System32\subst.exe" %%D: "%~1" >nul 2>&1 && set "%2=%%D:"
)
exit /b 0

:finish
if defined sdk_drive "%SystemRoot%\System32\subst.exe" %sdk_drive% /D
if defined rig_drive "%SystemRoot%\System32\subst.exe" %rig_drive% /D
if "%status%"=="0" (
    if /I "%~2"=="--build-only" (
        echo IO%pwm_pin% firmware built at "%firmware%\.pio\build\esp32-lab-rig-ads1115-io%pwm_pin%\firmware.bin".
    ) else if /I not "%~2"=="--check" echo IO%pwm_pin% upload complete. Check for IO%pwm_pin% in the rig dashboard.
) else (
    echo IO%pwm_pin% operation did not complete. See the error above.
)
if /I not "%~2"=="--check" if /I not "%~3"=="--no-pause" pause
exit /b %status%
