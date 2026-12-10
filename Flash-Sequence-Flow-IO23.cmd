@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "repo=%~dp0."
if not exist "%repo%\packaging\flash-lab-rig.cmd" set "repo=%USERPROFILE%\Documents\ChatGPT\water-ba\membrane-control-0130"
if not exist "%repo%\packaging\flash-lab-rig.cmd" (
    echo The sequence-flow flash helper was not found at "%repo%".
    if /I not "%~1"=="--check" pause
    exit /b 1
)
echo Membrane Control sequence flow firmware - ADC pressure A0, PWM IO23.
echo Using firmware in "%repo%\firmware".
call "%repo%\packaging\flash-lab-rig.cmd" 23 "%~1" --no-pause
set "status=%errorlevel%"
if /I not "%~1"=="--check" pause
exit /b %status%
