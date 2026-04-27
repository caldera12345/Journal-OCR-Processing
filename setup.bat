@echo off
REM ===================================================
REM Journal OCR Pipeline - first-time setup for Windows
REM
REM Run this once, after installing Python 3.11+ and Pandoc.
REM   - Python: https://www.python.org/downloads/
REM   - Pandoc: https://pandoc.org/installing.html
REM ===================================================

echo.
echo === Journal OCR Pipeline setup ===
echo.

REM Check Python
python --version >nul 2>&1
if errorlevel 1 (
    echo !! Python is not installed or not in PATH.
    echo    Install from https://www.python.org/downloads/
    echo    During install, CHECK the "Add to PATH" box.
    pause
    exit /b 1
)

REM Check Pandoc
pandoc --version >nul 2>&1
if errorlevel 1 (
    echo !! Pandoc is not installed or not in PATH.
    echo    Install from https://pandoc.org/installing.html
    pause
    exit /b 1
)

REM Create virtual environment
if not exist .venv (
    echo Creating virtual environment...
    python -m venv .venv
)

REM Activate and install
echo Installing Python packages...
call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt

REM Copy config template if needed
if not exist config.py (
    copy config.example.py config.py >nul
    echo.
    echo *** IMPORTANT ***
    echo Edit config.py and fill in:
    echo   - GEMINI_API_KEY  (from https://aistudio.google.com/apikey)
    echo   - ANTHROPIC_API_KEY  (optional, from https://console.anthropic.com/)
    echo                          Used only for complex spatial-layout pages
    echo                          like family trees. Leave blank to use Gemini for everything.
    echo   - JOURNALS_ROOT, OUTPUT_ROOT  (your folder paths)
    echo.
)

echo.
echo === Setup complete ===
echo.
echo Next steps:
echo   1. Edit config.py with your API key and paths
echo   2. Run: .venv\Scripts\activate.bat
echo   3. Calibrate first:
echo      python calibrate.py "D:\Journals\NB01\masters\Journal 1 - 042.jpg"
echo   4. Then process a notebook:
echo      python pipeline.py --notebook NB01 --pages 1-5  ^(test on first 5^)
echo      python pipeline.py --notebook NB01              ^(full notebook^)
echo      python pipeline.py --all --resume               ^(everything^)
echo.
echo Output: one .docx per notebook in OUTPUT_ROOT
echo.
pause
