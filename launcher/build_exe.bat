@echo off
rem Build the single-file launcher exe (proxy + certs bundled inside).
rem Requirements: D:\OpenSpace_Extract_unity\ofps\venv has pyinstaller.
setlocal
set PY=D:\OpenSpace_Extract_unity\ofps\venv\Scripts\python.exe
set SRC=D:\OpenSpace_Extract\launcher
set PROXY=D:\OpenSpace_Extract\_tools\proxy
set STAGE=%SRC%\build

if not exist "%STAGE%" mkdir "%STAGE%"
copy /y "%PROXY%\devproxy.py" "%STAGE%\devproxy.py" >nul
copy /y "%PROXY%\server.crt"  "%STAGE%\server.crt"  >nul
copy /y "%PROXY%\server.key"  "%STAGE%\server.key"  >nul
copy /y "%PROXY%\ca.crt"      "%STAGE%\ca.crt"      >nul

"%PY%" -m PyInstaller --noconfirm --clean --onefile --windowed --name OpenSpaceLauncher ^
  --hidden-import http --hidden-import http.server --hidden-import http.client ^
  --hidden-import ssl --hidden-import urllib.parse --hidden-import socketserver ^
  --hidden-import mimetypes --hidden-import email --hidden-import email.utils --hidden-import html ^
  --distpath "%SRC%\dist" --workpath "%STAGE%\pyi" --specpath "%STAGE%" ^
  --add-data "%STAGE%\devproxy.py;proxy" ^
  --add-data "%STAGE%\server.crt;proxy" ^
  --add-data "%STAGE%\server.key;proxy" ^
  --add-data "%STAGE%\ca.crt;proxy" ^
  "%SRC%\launcher.py"

if errorlevel 1 (
  echo BUILD FAILED
  pause
  exit /b 1
)
echo.
echo Built: %SRC%\dist\OpenSpaceLauncher.exe
pause
