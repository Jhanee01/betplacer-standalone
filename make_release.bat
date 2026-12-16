@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"
title BetPlacer - Kiadas keszitese

rem ============================================================================
rem  FEJLESZTOI eszkoz - uj kiadas (release) keszitese.
rem  1) Kiolvassa az APP_VERSION-t a config.py-bol
rem  2) update.zip-et keszit a forrasbol (.env / *.session / logok kihagyva)
rem  3) gh release create v<VER> update.zip  (vagy felulirja, ha a tag letezik)
rem  Kell hozza: telepitett 'gh' CLI + bejelentkezve (gh auth login).
rem ============================================================================

rem -- Verzio a config.py-bol --------------------------------------------------
for /f "delims=" %%v in ('python -c "import config; print(config.APP_VERSION)"') do set "VER=%%v"
if "%VER%"=="" (
    echo HIBA: nem sikerult kiolvasni az APP_VERSION-t a config.py-bol.
    pause
    exit /b 1
)
echo Verzio: v%VER%
echo.

rem -- Csak a gitben kovetett fajlok kerulnek a csomagba --------------------------
rem  A repo es a kiadas NYILVANOS. Korabban minden fajl bement, amit nem zartunk ki
rem  nev szerint - egy elfelejtett kizaras egy jelszot vagy munkamenetet is
rem  kiadhatott volna. Uj forrasfajlt ezert elobb 'git add'-olni kell.
set "UJ="
for /f "delims=" %%f in ('git ls-files --others --exclude-standard') do (
    echo   NINCS A GITBEN: %%f
    set "UJ=1"
)
if defined UJ (
    echo.
    echo HIBA: a fenti fajlok nincsenek a gitben, kimaradnanak a kiadasbol.
    echo 'git add' ^(ha a program resze^) vagy .gitignore ^(ha nem^), majd ujra.
    pause
    exit /b 1
)

echo Csomag keszitese (update.zip)...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$st='_release_staging';" ^
  "if(Test-Path $st){Remove-Item -Recurse -Force $st};" ^
  "git ls-files | Where-Object { $_ -notmatch '^(tests|docs)/' } | ForEach-Object { $cel=Join-Path $st $_; New-Item -ItemType Directory -Force (Split-Path $cel) | Out-Null; Copy-Item -LiteralPath $_ -Destination $cel };" ^
  "if(Test-Path 'update.zip'){Remove-Item -Force 'update.zip'};" ^
  "Compress-Archive -Path ($st+'\*') -DestinationPath 'update.zip' -Force;" ^
  "Remove-Item -Recurse -Force $st"

if not exist "update.zip" (
    echo HIBA: az update.zip nem jott letre.
    pause
    exit /b 1
)
echo Csomag kesz: update.zip
echo.

rem -- Release kiadasa ---------------------------------------------------------
echo gh release create v%VER% ...
gh release create v%VER% update.zip --title "v%VER%" --notes "BetPlacer v%VER%"
if errorlevel 1 (
    echo.
    echo A tag valoszinuleg mar letezik - asset felulirasa --clobber-rel...
    gh release upload v%VER% update.zip --clobber
)

echo.
echo ============================================
echo  KESZ. Kiadva: v%VER%
echo ============================================
pause
endlocal
