# Puts an Apply10 shortcut on your desktop. Run it again after moving the project folder.
# Usage: powershell -ExecutionPolicy Bypass -File scripts\create-shortcut.ps1
$ErrorActionPreference = "Stop"

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root ".venv\Scripts\python.exe"
$icon = Join-Path $root "assets\apply10.ico"
if (-not (Test-Path $python)) {
    throw "No virtual environment at $python. Follow the setup steps in README.md first."
}

$desktop = [Environment]::GetFolderPath("Desktop")
$path = Join-Path $desktop "Apply10.lnk"
$shell = New-Object -ComObject WScript.Shell

if (Test-Path $path) {
    $existing = $shell.CreateShortcut($path)
    if ($existing.Arguments -notlike "*run.py*") {
        throw "$path already exists and isn't an Apply10 shortcut, so it was left alone."
    }
}

$shortcut = $shell.CreateShortcut($path)
$shortcut.TargetPath = $python
$shortcut.Arguments = "run.py --open"
$shortcut.WorkingDirectory = $root
$shortcut.WindowStyle = 7  # Starts minimized. Close that window to stop the app.
$shortcut.Description = "Start Apply10 and open it in your browser"
if (Test-Path $icon) {
    $shortcut.IconLocation = "$icon,0"
}
$shortcut.Save()
Write-Output "Created $path"
