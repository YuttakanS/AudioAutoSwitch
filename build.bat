@echo off
cd /d "%~dp0"
echo [1/3] Installing packages...
python -m pip install --upgrade pyinstaller customtkinter hidapi pycaw comtypes pystray pillow || goto :err
echo [2/3] Creating icon...
python audio_autoswitch_gui.py --make-ico || goto :err
echo [3/3] Building exe...
python -m PyInstaller --noconfirm --onefile --windowed --name AudioAutoSwitch --icon icon.ico ^
  --collect-data customtkinter --hidden-import pystray._win32 audio_autoswitch_gui.py || goto :err
echo.
echo DONE:  %~dp0dist\AudioAutoSwitch.exe
pause
exit /b 0
:err
echo.
echo BUILD FAILED - copy the error above and send it to Claude
pause
exit /b 1
