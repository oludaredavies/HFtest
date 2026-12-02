<#
.SYNOPSIS
  Group Policy computer startup script: install or upgrade Grafana Alloy from a file share.

.DESCRIPTION
  Runs as SYSTEM at boot on every computer the GPO applies to. Does nothing if the right
  Alloy version is already installed and running. Otherwise installs it silently, writes the
  bootstrap config, sets the token and site for the service, and starts it. Fleet Management
  does the rest.

  Site: the -Site parameter if given, else the computer's Active Directory site name, so one
  GPO linked at domain level gives every server its own site.

.NOTES
  Share layout (\\<server>\alloy$):
    alloy-installer-windows-amd64.exe
    config.alloy          the bootstrap
    version.txt           e.g. v1.22.0; bump it and drop in the new installer to upgrade the estate
    token.txt             Grafana Cloud token; share and file readable by Domain Computers only
  GPO: Computer Configuration > Policies > Windows Settings > Scripts > Startup > PowerShell Scripts,
  parameters e.g. -Share \\fs01\alloy$
  Log: C:\Windows\Temp\alloy-gpo.log
#>
param(
  [string] $Share = "\\fs01\alloy$",
  [string] $Site
)
$ErrorActionPreference = "Stop"
Start-Transcript -Path C:\Windows\Temp\alloy-gpo.log -Append | Out-Null
try {
  $want = (Get-Content "$Share\version.txt" -Raw).Trim()
  $exe = "C:\Program Files\GrafanaLabs\Alloy\alloy-windows-amd64.exe"
  $have = if (Test-Path $exe) { ((& $exe --version | Select-Object -First 1) -split " ")[2] } else { "" }
  $svc = Get-Service Alloy -ErrorAction SilentlyContinue
  if ($have -eq $want -and $svc.Status -eq "Running") { "Alloy $have running, nothing to do"; return }

  if (-not $Site) {
    try { $Site = [System.DirectoryServices.ActiveDirectory.ActiveDirectorySite]::GetComputerSite().Name } catch { $Site = "unknown" }
  }
  "Installing Alloy $want (had '$have'), site $Site"

  Copy-Item "$Share\alloy-installer-windows-amd64.exe" C:\Windows\Temp\ -Force
  $p = Start-Process C:\Windows\Temp\alloy-installer-windows-amd64.exe -ArgumentList "/S", "/DISABLEREPORTING=yes" -Wait -PassThru
  Remove-Item C:\Windows\Temp\alloy-installer-windows-amd64.exe -Force
  if ($p.ExitCode -ne 0) { throw "installer exit code $($p.ExitCode)" }

  Set-Content -Path "C:\Program Files\GrafanaLabs\Alloy\config.alloy" -Value (Get-Content "$Share\config.alloy" -Raw) -NoNewline

  $token = (Get-Content "$Share\token.txt" -Raw).Trim()
  $key = "HKLM:\SOFTWARE\GrafanaLabs\Alloy"
  Set-ItemProperty -Path $key -Name Environment -Type MultiString -Value @("GCLOUD_RW_API_KEY=$token", "ALLOY_SITE=$Site")
  $acl = Get-Acl $key
  $acl.SetAccessRuleProtection($true, $false)
  foreach ($who in "BUILTIN\Administrators", "NT AUTHORITY\SYSTEM") {
    $acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule($who, "FullControl", "ContainerInherit", "None", "Allow")))
  }
  Set-Acl $key $acl

  Restart-Service Alloy
  "Alloy " + (Get-Service Alloy).Status
} catch {
  "FAILED: $($_.Exception.Message)"
} finally {
  Stop-Transcript | Out-Null
}
