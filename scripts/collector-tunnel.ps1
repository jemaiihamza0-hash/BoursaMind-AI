# Keeps the loopback tunnel to Collector Pro (VPS, read-only reader API) alive.
# Uses the existing SSH access through ssh-agent: no key or secret is read or stored here.
# A tunnel that survives a sleep/resume but no longer forwards is detected by probing
# /health and is replaced. Run hidden:  scripts\collector-tunnel.ps1 -Background
param(
    [string]$Target = "ubuntu@57.129.153.191",
    [int]$Port = 18481,
    [int]$ProbeSeconds = 30,
    [switch]$Background
)
$ErrorActionPreference = "Stop"
$ssh = Join-Path $env:WINDIR "System32\OpenSSH\ssh.exe"
$log = Join-Path (Split-Path -Parent $PSScriptRoot) ".sync4-final-20261208\tunnel.log"

if ($Background) {
    $self = Get-CimInstance Win32_Process -Filter "Name='powershell.exe'" |
        Where-Object { $_.CommandLine -match "collector-tunnel\.ps1" -and $_.ProcessId -ne $PID }
    if ($self) { throw "Superviseur de tunnel deja actif (PID $($self.ProcessId -join ', '))." }
    Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @(
        "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", $PSCommandPath,
        "-Target", $Target, "-Port", $Port, "-ProbeSeconds", $ProbeSeconds) | Out-Null
    "Superviseur de tunnel demarre. Journal : $log"
    return
}

function Write-Log($message) {
    "$(Get-Date -Format o) $message" | Out-File $log -Append -Encoding utf8
}

function Test-Collector {
    try { Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 10 | Out-Null; return $true }
    catch { return $false }
}

function Get-Tunnels {
    Get-CimInstance Win32_Process -Filter "Name='ssh.exe'" |
        Where-Object { $_.CommandLine -match "-L 127\.0\.0\.1:$($Port):127\.0\.0\.1:$Port" }
}

Write-Log "supervisor start (pid $PID)"
$failures = 0
while ($true) {
    if (Test-Collector) {
        $failures = 0
    } else {
        $failures += 1
        # Two failed probes in a row: the forward is dead even if ssh.exe is still running.
        if ($failures -ge 2) {
            foreach ($stale in Get-Tunnels) {
                Stop-Process -Id $stale.ProcessId -Force -ErrorAction SilentlyContinue
                Write-Log "stopped stale tunnel pid $($stale.ProcessId)"
            }
            Start-Process -FilePath $ssh -WindowStyle Hidden -ArgumentList @(
                "-N", "-o", "BatchMode=yes", "-o", "ExitOnForwardFailure=yes",
                "-o", "ServerAliveInterval=15", "-o", "ServerAliveCountMax=3",
                "-L", "127.0.0.1:$($Port):127.0.0.1:$Port", $Target) | Out-Null
            Write-Log "tunnel started"
            Start-Sleep -Seconds 5
            Write-Log ("probe after start: " + (Test-Collector))
            $failures = 0
        }
    }
    Start-Sleep -Seconds $ProbeSeconds
}
