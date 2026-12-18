@echo off
setlocal
rem Build a deployment ZIP with the bundled Python; no extra tools are needed.
rem For unattended use: PackDeployment.cmd --no-pause
if not exist "%~dp0runtime\python.exe" (
    echo Packaging failed: runtime\python.exe is missing.
    echo Restore the private Python runtime before packaging.
    if /I not "%~1"=="--no-pause" pause
    exit /b 1
)
"%~dp0runtime\python.exe" "%~dp0Source\pack_deployment.py" %*
set "pack_exit=%errorlevel%"
if /I not "%~1"=="--no-pause" pause
exit /b %pack_exit%
