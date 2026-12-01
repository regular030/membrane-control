@echo off
setlocal
set "launcher=%~dp0packaging\flash-lab-rig.cmd"
call "%launcher%" 27 "%~1"
exit /b %errorlevel%
