@echo off
setlocal
title QuantumSalesV2 Dashboard
rem Keep the server attached to this console so startup failures stay visible.
"%~dp0runtime\python.exe" -u "%~dp0Source\application.py" --port 56659
if errorlevel 1 (
    echo.
    echo Dashboard gagal dibuka. Lihat pesan di atas atau Logs\python_errors.log.
) else (
    echo.
    echo Dashboard telah ditutup, atau sudah berjalan di jendela lain.
)
rem pause
