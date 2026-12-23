@echo off
rem Richtet die venv ein und macht src/ importierbar (relative .pth, siehe pyproject.toml).
cd /d "%~dp0"
uv sync || exit /b 1
> ".venv\Lib\site-packages\selfwhisper_src.pth" echo ..\..\..\src
echo OK
