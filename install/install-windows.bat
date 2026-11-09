@echo off
rem Architecture Apps for Claude - one-time setup for Windows.
rem 1) installs "uv", the small helper that runs the connection
rem 2) copies the Rhino and Revit add-ons to  %USERPROFILE%\ArchApps\bridges
rem Nothing is deleted. Safe to run again.

echo Setting up Architecture Apps for Claude...
where uv >nul 2>nul
if errorlevel 1 (
  echo Installing the helper program ^(uv^)...
  powershell -NoProfile -ExecutionPolicy Bypass -Command "irm https://astral.sh/uv/install.ps1 | iex"
) else (
  echo Helper program already installed.
)

xcopy /E /I /Y "%~dp0..\bridges" "%USERPROFILE%\ArchApps\bridges" >nul
echo.
echo Add-ons copied to: %USERPROFILE%\ArchApps\bridges
echo.
echo Done. Now quit the Claude app completely, open it again,
echo and ask Claude: "connect my architecture apps".
echo.
pause
