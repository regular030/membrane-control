@echo off
setlocal
set "launcher=%~dp0packaging\flash-lab-rig.cmd"
call "%launcher%" 23 "%~1"
exit /b %errorlevel%
