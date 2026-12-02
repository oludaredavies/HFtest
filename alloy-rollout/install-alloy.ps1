<#
.SYNOPSIS
  Install Grafana Alloy on many Windows servers from one box, over WinRM. No deployment tool needed.

.DESCRIPTION
  For every host in the hosts file: copy the installer and config, install silently, set the
  token and site for the Alloy service, start it. Each Alloy then registers with Grafana Cloud
  Fleet Management, which sends it the collection config. Hosts run in parallel.
  Safe to re-run: a host that already has Alloy is upgraded in place and gets the new config.

.PARAMETER HostsFile
  One host per line: "name" or "name,site". Lines starting with # are ignored.

.PARAMETER Site
  Site for every host that has no site in the file. A site admin runs the script for their
  own site with -Site <name>.

.PARAMETER Credential
  Admin account on the targets. Leave out on a domain to use your own login. A local account
  name without a domain ("svc-alloy") is used as <host>\svc-alloy on each host.

.EXAMPLE
  $env:GCLOUD_RW_API_KEY = "<token>"     # or leave unset and paste it at the prompt
  .\install-alloy.ps1 -HostsFile .\hosts.txt -Site site-a

.NOTES
  Needs, beside the script: alloy-installer-windows-amd64.exe and config.alloy (the bootstrap).
  Targets need WinRM (on by default on Windows Server; Enable-PSRemoting if not) and TCP 5985
  open from this box. The token never goes on a command line or into a file.
#>
param(
  [Parameter(Mandatory)] [string] $HostsFile,
  [string] $Site,
  [pscredential] $Credential,
  [string] $InstallerPath = (Join-Path $PSScriptRoot "alloy-installer-windows-amd64.exe"),
  [string] $ConfigPath = (Join-Path $PSScriptRoot "config.alloy"),
  [int] $ThrottleLimit = 20
)
$ErrorActionPreference = "Stop"

foreach ($f in $InstallerPath, $ConfigPath, $HostsFile) {
  if (-not (Test-Path $f)) { throw "Not found: $f" }
}

$token = $env:GCLOUD_RW_API_KEY
if (-not $token) {
  $sec = Read-Host "Grafana Cloud token" -AsSecureString
  $token = [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($sec))
}

$targets = Get-Content $HostsFile | ForEach-Object { $_.Trim() } | Where-Object { $_ -and -not $_.StartsWith("#") } | ForEach-Object {
  $name, $hostSite = $_.Split(",", 2) | ForEach-Object { $_.Trim() }
  if (-not $hostSite) { $hostSite = $Site }
  if (-not $hostSite) { throw "No site for ${name}: add ',<site>' in $HostsFile or pass -Site" }
  [pscustomobject]@{ Name = $name; Site = $hostSite }
}

# Runs on each target, as admin.
$remote = {
  param($Site, $Token)
  $ErrorActionPreference = "Stop"
  $exe = "C:\Windows\Temp\alloy-installer-windows-amd64.exe"
  $p = Start-Process $exe -ArgumentList "/S", "/DISABLEREPORTING=yes" -Wait -PassThru
  if ($p.ExitCode -ne 0) { throw "installer exit code $($p.ExitCode)" }

  # Config: copy over the installer's default, which keeps its locked-down file permissions.
  $dir = "C:\Program Files\GrafanaLabs\Alloy"
  Set-Content -Path "$dir\config.alloy" -Value (Get-Content "C:\Windows\Temp\config.alloy" -Raw) -NoNewline

  # Token and site go into the service's environment (registry), readable by Administrators and SYSTEM only.
  $key = "HKLM:\SOFTWARE\GrafanaLabs\Alloy"
  Set-ItemProperty -Path $key -Name Environment -Type MultiString -Value @("GCLOUD_RW_API_KEY=$Token", "ALLOY_SITE=$Site")
  $acl = Get-Acl $key
  $acl.SetAccessRuleProtection($true, $false)
  foreach ($who in "BUILTIN\Administrators", "NT AUTHORITY\SYSTEM") {
    $acl.AddAccessRule((New-Object Security.AccessControl.RegistryAccessRule($who, "FullControl", "ContainerInherit", "None", "Allow")))
  }
  Set-Acl $key $acl

  Remove-Item $exe, "C:\Windows\Temp\config.alloy" -Force
  Restart-Service Alloy
  Start-Sleep 5
  $ready = try { (Invoke-WebRequest "http://localhost:12345/-/ready" -UseBasicParsing -TimeoutSec 10).StatusCode } catch { $_.Exception.Message }
  [pscustomobject]@{ Service = (Get-Service Alloy).Status.ToString(); Ready = $ready }
}

# One background job per host: session, copy, install. Up to $ThrottleLimit at once.
$worker = {
  param($Name, $Site, $Token, [pscredential] $Credential, $InstallerPath, $ConfigPath, $Remote)
  $ErrorActionPreference = "Stop"
  $t0 = Get-Date
  try {
    $opts = @{ ComputerName = $Name }
    if ($Credential) {
      # A bare local account name ("svc-alloy") must be HOST\svc-alloy on each target (workgroup servers).
      if ($Credential.UserName -notmatch '[\\@]') { $Credential = New-Object pscredential("$Name\$($Credential.UserName)", $Credential.Password) }
      $opts.Credential = $Credential
    }
    $s = New-PSSession @opts
    Copy-Item $InstallerPath -Destination "C:\Windows\Temp\alloy-installer-windows-amd64.exe" -ToSession $s
    Copy-Item $ConfigPath -Destination "C:\Windows\Temp\config.alloy" -ToSession $s
    $r = Invoke-Command -Session $s -ScriptBlock ([scriptblock]::Create($Remote)) -ArgumentList $Site, $Token
    Remove-PSSession $s
    [pscustomobject]@{ Host = $Name; Site = $Site; Result = "OK"; Service = $r.Service; Ready = $r.Ready; Seconds = [int]((Get-Date) - $t0).TotalSeconds }
  } catch {
    [pscustomobject]@{ Host = $Name; Site = $Site; Result = "FAILED: $($_.Exception.Message)"; Service = ""; Ready = ""; Seconds = [int]((Get-Date) - $t0).TotalSeconds }
  }
}

$start = Get-Date
$jobs = @()
foreach ($t in $targets) {
  while (@($jobs | Where-Object State -eq "Running").Count -ge $ThrottleLimit) { Start-Sleep 1 }
  $jobs += Start-Job -ScriptBlock $worker -ArgumentList $t.Name, $t.Site, $token, $Credential, (Resolve-Path $InstallerPath).Path, (Resolve-Path $ConfigPath).Path, $remote.ToString()
}
$results = $jobs | Wait-Job | Receive-Job | Select-Object Host, Site, Result, Service, Ready, Seconds
$jobs | Remove-Job
$results | Format-Table -AutoSize | Out-String -Width 200
"{0} hosts, {1} OK, total {2:n0} s" -f @($results).Count, @($results | Where-Object Result -eq "OK").Count, ((Get-Date) - $start).TotalSeconds
if (@($results | Where-Object Result -ne "OK").Count) { exit 1 }
