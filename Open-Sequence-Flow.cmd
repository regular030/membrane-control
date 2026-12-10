@echo off
setlocal EnableExtensions DisableDelayedExpansion
set "repo=%~dp0."
if not exist "%repo%\desktop\src\membrane_control\__main__.py" set "repo=%USERPROFILE%\Documents\ChatGPT\water-ba\membrane-control-0130"
set "app_dir=%repo%\desktop\src"
set "app_deps=%LOCALAPPDATA%\Temp\membrane-dashboard-deps"
set "tools=%LOCALAPPDATA%\Programs\MembraneControl\tools"
if not exist "%tools%\.venv\Scripts\python.exe" set "tools=%USERPROFILE%\AppData\Local\Programs\MembraneControl\tools"
if not exist "%app_deps%\PySide6" set "app_deps=%USERPROFILE%\AppData\Local\Temp\membrane-dashboard-deps"
set "python=%tools%\.venv\Scripts\python.exe"
if not exist "%app_dir%\membrane_control\__main__.py" (
    echo The sequence-flow project was not found at "%repo%".
    goto failed
)
if not exist "%python%" (
    echo The Membrane Control Python runtime was not found at "%python%".
    goto failed
)
if not exist "%app_deps%\PySide6" (
    echo The Membrane Control desktop dependencies were not found at "%app_deps%".
    goto failed
)
set "PYTHONPATH=%app_dir%;%app_deps%"
set "PATH=%tools%\.venv\Scripts;%tools%\python-3.14.10;%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\Wbem"
pushd "%repo%" || goto failed
echo Opening Membrane Control sequence-flow from "%repo%".
if /I "%~1"=="--check" goto check
"%python%" -B -m membrane_control --presets-dir "%repo%\presets"
set "status=%errorlevel%"
popd
if not "%status%"=="0" echo Membrane Control exited with code %status%. See the error above.
pause
exit /b %status%

:check
"%python%" -B -m membrane_control --help
set "status=%errorlevel%"
popd
exit /b %status%

:failed
if /I not "%~1"=="--check" pause
exit /b 1
