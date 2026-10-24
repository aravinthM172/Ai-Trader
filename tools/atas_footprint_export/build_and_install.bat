@echo off
rem Build the ATAS footprint exporter and copy it into ATAS X's indicator folder.
rem Needs the .NET 10 SDK once:  winget install Microsoft.DotNet.SDK.10
rem Close ATAS X first (it locks loaded indicator DLLs).
cd /d "%~dp0"
dotnet build -c Release || goto :fail
copy /y "bin\Release\net10.0\GoldAi.FootprintCsvExport.dll" "%APPDATA%\ATAS X\Indicators\" || goto :fail
echo.
echo Installed. Start ATAS X, open an ES or NQ chart (5 min), Indicators -> "Footprint CSV Export".
echo CSV files appear in %USERPROFILE%\Documents\ATAS_footprint_export
exit /b 0
:fail
echo BUILD OR COPY FAILED
exit /b 1
