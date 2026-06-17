# setup_arduino_cli.ps1 — Run ONCE to prepare arduino-cli for Wokwi.
# Usage: right-click → "Run with PowerShell"  (or: pwsh -File wokwi\setup_arduino_cli.ps1)

$ErrorActionPreference = "Stop"

# ── 1. Check / install arduino-cli ───────────────────────────────────────────
if (-not (Get-Command "arduino-cli" -ErrorAction SilentlyContinue)) {
    Write-Host "`nInstalling arduino-cli via winget..." -ForegroundColor Cyan
    winget install --id ArduinoCLI.ArduinoCLI --exact --accept-source-agreements --accept-package-agreements
    # Refresh PATH for this session
    $env:PATH = [System.Environment]::GetEnvironmentVariable("PATH", "Machine") + ";" +
                [System.Environment]::GetEnvironmentVariable("PATH", "User")
} else {
    Write-Host "arduino-cli already installed: $(arduino-cli version)" -ForegroundColor Green
}

# ── 2. Install AVR core ───────────────────────────────────────────────────────
Write-Host "`nUpdating core index..." -ForegroundColor Cyan
arduino-cli core update-index

Write-Host "Installing arduino:avr core..." -ForegroundColor Cyan
arduino-cli core install arduino:avr

# ── 3. Install required libraries ─────────────────────────────────────────────
Write-Host "`nInstalling libraries..." -ForegroundColor Cyan
arduino-cli lib install "OneWire"
arduino-cli lib install "DallasTemperature"
arduino-cli lib install "ArduinoJson"

# ── 4. Test compile ───────────────────────────────────────────────────────────
$root = Split-Path $PSScriptRoot -Parent
Write-Host "`nTest-compiling sketch..." -ForegroundColor Cyan
arduino-cli compile `
    --fqbn arduino:avr:uno `
    --output-dir "$PSScriptRoot\build" `
    "$root\laser_farm_controller\laser_farm_controller.ino"

Write-Host "`nAll done! Firmware is at wokwi\build\laser_farm_controller.ino.hex" -ForegroundColor Green
Write-Host "Open wokwi\wokwi.toml in VS Code and press F1 → 'Wokwi: Start Simulator'" -ForegroundColor Yellow
