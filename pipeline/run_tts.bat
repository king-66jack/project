@echo off
chcp 65001 >nul
echo ==========================================
echo   CosyVoice3 字幕配音 - 奥黛塔音色 (SRT -^> WAV)
echo ==========================================
set /p "SRT=请输入字幕文件(SRT)的完整路径: "
if not exist "%SRT%" (
    echo [错误] 文件不存在: %SRT%
    pause
    exit /b 1
)
set "OUT=%~dp0..\workspace\output.wav"
echo.
echo 正在合成，请稍候...
"%~dp0..\server\tts\.venv\Scripts\python.exe" "%~dp0subtitle_to_audio.py" --srt "%SRT%" --mode align --output "%OUT%"
echo.
echo 输出文件: %OUT%
pause
