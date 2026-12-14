@echo off
setlocal
cd /d "%~dp0"
echo [1/4] Creating Python virtual environment...
py -3 -m venv .venv
if errorlevel 1 goto failed
echo [2/4] Installing dependencies...
.venv\Scripts\python.exe -m pip install --upgrade pip
if errorlevel 1 goto failed
.venv\Scripts\python.exe -m pip install -r requirements.txt
if errorlevel 1 goto failed
echo [3/4] Preparing local configuration...
if not exist config.json copy config.example.json config.json >nul
if not exist study_sources mkdir study_sources
if not exist resume.json copy resume.example.json resume.json >nul
echo [4/4] Done.
echo.
echo Next:
echo 1. Edit config.json and enter your DeepSeek API Key.
echo 2. Put your course textbook at study_sources\textbook.docx.
echo 3. Optionally put reviewed questions at study_sources\reference_questions.docx.
echo 4. Run start.cmd.
pause
exit /b 0
:failed
echo Setup failed. Check that Python 3.10+ and the Python launcher are installed.
pause
exit /b 1
