@echo off
REM Build the Tractor Tuesday .exe. Run this from inside the
REM tractor-tuesday folder, on Windows.

echo === Setting up build environment ===
python -m venv build_venv
call build_venv\Scripts\activate.bat

echo === Installing dependencies ===
pip install -r requirements.txt
pip install pyinstaller

echo === Building TractorTuesday.exe (this takes a few minutes) ===
pyinstaller tractor_tuesday.spec --noconfirm

echo === Copying .env and data folder next to the .exe ===
if exist ".env" copy ".env" "dist\.env" >nul
if exist "data" xcopy /E /I /Y "data" "dist\data" >nul

echo.
echo === Done ===
echo Your app is at: dist\TractorTuesday.exe
echo Double-click it to run — it opens your browser automatically.
echo You can move the whole "dist" folder anywhere; just keep
echo TractorTuesday.exe, .env, and the data folder together.
pause
