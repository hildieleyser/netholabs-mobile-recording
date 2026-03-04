@echo off
setlocal
set PY=C:\Users\chris\AppData\Local\Programs\Python\Python311\python.exe
set DIR=C:\Users\chris\LSL_Tools

echo ============================================================
echo   Netholabs Mobile LSL Multi-Device Launcher
echo ============================================================
echo.

:: ── 1. DSI-24 EEG headset (Bluetooth COM3) ────────────────────────────────
echo [1/7] Starting DSI-24 EEG bridge (COM3)...
echo       Make sure DSI-24 is powered on and paired via Bluetooth.
start "DSI24 LSL" "%PY%" "%DIR%\dsi24_lsl.py"
timeout /t 5 /nobreak >nul
echo.

:: ── 2. StretchSense gloves (VMC/OSC) ──────────────────────────────────────
echo [2/7] Starting StretchSense gloves bridge (VMC OSC port 39539)...
echo       Make sure StretchSense XR Game is running with VMC output enabled.
start "StretchSense LSL" "%PY%" "%DIR%\stretchsense_lsl.py"
timeout /t 2 /nobreak >nul
echo.

:: ── 3. Tobii Pro Glasses 3 (WiFi) ─────────────────────────────────────────
echo [3/7] Starting Tobii Pro Glasses 3 bridge (auto-discover)...
echo       Make sure glasses are powered on and on the same WiFi network.
echo       (If auto-discovery fails, restart with: --address ^<IP^>)
start "TobiiGlasses LSL" "%PY%" "%DIR%\tobii_glasses_lsl.py"
timeout /t 3 /nobreak >nul
echo.

:: ── 4. Pupil Labs Neon (WiFi) ─────────────────────────────────────────────
echo [4/7] Starting Pupil Labs Neon bridge (auto-discover)...
echo       Make sure the Neon Companion app is running on the phone
echo       and the phone is on the same WiFi network as this PC.
echo       (If auto-discovery fails, restart with: --ip ^<PHONE_IP^>)
start "PupilNeon LSL" "%PY%" "%DIR%\pupil_neon_lsl.py"
timeout /t 5 /nobreak >nul
echo.

:: ── 5. LabRecorder ─────────────────────────────────────────────────────────
echo [5/7] Starting LabRecorder...
start "" "%DIR%\LabRecorder\LabRecorder\LabRecorder.exe"
timeout /t 2 /nobreak >nul
echo.

:: ── 6. Stream check ───────────────────────────────────────────────────────
echo [6/7] Checking mobile LSL streams (waiting up to 5 s)...
echo.
"%PY%" "%DIR%\check_mobile_streams.py"
echo.

:: ── 7. Live dashboard ────────────────────────────────────────────────────
echo [7/7] Launching mobile live dashboard...
echo (Close the dashboard window to stop; LabRecorder keeps recording.)
echo.
start "Mobile Dashboard" "%PY%" "%DIR%\mobile_dashboard.py"

echo ============================================================
echo   All bridges launched. Use the dashboard or LabRecorder to record.
echo   Close this window when done.
echo ============================================================
echo.
echo Done. Press any key to close this window.
pause >nul
endlocal
