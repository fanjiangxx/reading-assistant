@echo off
setlocal
cd /d "%~dp0" || exit /b 1
if not exist ".env" (
    echo Missing project .env
    exit /b 1
)
rem Compose normally lets inherited variables override the project .env.
set "DEEPSEEK_API_KEY="
set "DEEPSEEK_BASE_URL="
set "FINRAG_MODEL="
docker compose --env-file .env -f compose.zhiye.yml up -d --build --wait
exit /b %errorlevel%
