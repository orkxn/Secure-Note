@echo off
rem Starts the Ders Notu Dagitim Sistemi with Docker and publishes it through a Cloudflare Quick Tunnel.
chcp 65001 >nul
setlocal
cd /d "%~dp0"

echo.
echo === Ders Notu Dagitim Sistemi baslatiliyor ===
echo.

if not exist ".env" (
    echo HATA: .env dosyasi bulunamadi. Once .env.example dosyasini .env olarak kopyalayin.
    goto :fail
)

where docker >nul 2>&1
if errorlevel 1 (
    echo HATA: Docker bulunamadi. Docker Desktop kurulu olmali.
    goto :fail
)

where cloudflared >nul 2>&1
if errorlevel 1 (
    echo HATA: cloudflared bulunamadi. Kurmak icin: winget install --id Cloudflare.cloudflared
    goto :fail
)

docker info >nul 2>&1
if not errorlevel 1 goto :docker_ready

echo Docker Desktop calismiyor, baslatiliyor...
set "DOCKER_EXE=%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
if not exist "%DOCKER_EXE%" (
    echo HATA: Docker Desktop su yolda bulunamadi: %DOCKER_EXE%
    goto :fail
)
start "" "%DOCKER_EXE%"

set /a WAITED=0
:wait_docker
ping -n 6 127.0.0.1 >nul
set /a WAITED+=5
docker info >nul 2>&1
if not errorlevel 1 goto :docker_ready
if %WAITED% GEQ 180 (
    echo HATA: Docker Desktop 3 dakika icinde hazir olmadi.
    goto :fail
)
goto :wait_docker

:docker_ready
echo Docker hazir. Uygulama derleniyor ve baslatiliyor...
docker compose up --build -d
if errorlevel 1 (
    echo HATA: docker compose basarisiz. Yukaridaki mesaja bakin.
    goto :fail
)

echo Uygulama hazir olana kadar bekleniyor...
set /a WAITED=0
:wait_app
curl -s -o nul -w "%%{http_code}" http://127.0.0.1:8000/healthz | findstr "200" >nul
if not errorlevel 1 goto :app_ready
if %WAITED% GEQ 120 (
    echo HATA: Uygulama 2 dakika icinde yanit vermedi. Loglar icin: docker compose logs web
    goto :fail
)
ping -n 4 127.0.0.1 >nul
set /a WAITED+=3
goto :wait_app

:app_ready
echo Uygulama hazir (yerel): http://127.0.0.1:8000
echo.
echo Cloudflare Tunnel baslatiliyor...
rem A tunnel left running from an earlier start would hold the old address; stop it first.
taskkill /IM cloudflared.exe /F >nul 2>&1
if exist tunnel.log del /q tunnel.log
start "Cloudflare Tunnel - bu pencereyi kapatmayin" /min cmd /c "cloudflared tunnel --url http://127.0.0.1:8000 > tunnel.log 2>&1"

rem Wait for the real https address in the log (not just the word trycloudflare.com,
rem which cloudflared prints before the address), then show it and open it.
powershell -NoProfile -Command "$u=$null; for($i=0;$i -lt 45;$i++){ $m=[regex]::Match((Get-Content -Raw -ErrorAction SilentlyContinue 'tunnel.log'),'https://[a-z0-9-]+\.trycloudflare\.com'); if($m.Success){ $u=$m.Value; break }; Start-Sleep -Seconds 2 }; if($u){ Write-Output ''; Write-Output ('Site hazir: ' + $u); Start-Process $u; exit 0 } else { Write-Output 'HATA: Tunel adresi alinamadi. tunnel.log dosyasina bakin.'; exit 1 }"
if errorlevel 1 goto :fail
echo.
echo Bu adres her baslatmada degisir. Sabit adres icin alan adi gerekir (README).
echo Tuneli kapatmak icin "Cloudflare Tunnel" penceresini kapatin.
echo Uygulamayi durdurmak icin bu klasorde: docker compose down
echo.
pause
exit /b 0

:fail
echo.
pause
exit /b 1
