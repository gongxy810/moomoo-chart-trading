@echo off
cd /d "%~dp0"
python -c "import moomoo" 2>nul || (
    echo 正在安装 moomoo-api 依赖...
    python -m pip install moomoo-api
)
start "" "http://127.0.0.1:8766"
python server.py
pause
