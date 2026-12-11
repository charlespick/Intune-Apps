<#
.SYNOPSIS
Installs or removes a single-executable tool on the device. Runs from the
Intune package, as SYSTEM.

.DESCRIPTION
Install copies every file in the package except this script to
C:\Program Files\Makerland Packaged\<Name>, replacing what was there, and puts
that folder at the front of the system PATH (unless -NoPath). With
-SetVariable it also points those machine environment variables at one of the
installed files, and with -SetValue it sets machine environment variables to
fixed values. Uninstall deletes the folder, takes it off the PATH and removes
the variables it set, if they still hold what it set.

The new files are staged next to the install folder first, so a failed copy
leaves the old version working. A file that is in use (a long-running kubectl
port-forward, say) cannot be deleted, but it can be renamed: it is moved
aside to <file>.<guid>.old and deleted at the next restart, so install and
uninstall still finish.

The PATH is read from the registry every time, never from $env:Path: this
process's copy was taken when it started and misses anything another install
has added since. These scripts change it under a machine-wide mutex, so two
of them running at once cannot each write back a PATH without the other's
entry; other installers are not covered by the mutex. The value keeps its
REG_EXPAND_SZ type and unexpanded %variables%. The folder goes first so our
copy wins over another one already on the PATH (Docker Desktop ships a
kubectl). Users see the change in programs started after they next sign in.

Written for Windows PowerShell 5.1. Uses the 64-bit Program Files and
registry view even if Intune starts it as a 32-bit process.

.PARAMETER Action
Install or Uninstall.

.PARAMETER Name
The tool's folder under C:\Program Files\Makerland Packaged. Letters, digits,
spaces, '.', '_' and '-', starting and ending with a letter or digit.

.PARAMETER NoPath
Do not add the folder to the system PATH (a data-only package).

.PARAMETER SetVariable
Machine environment variables to point at -VariableFile in the install
folder. Comma-separated, because powershell.exe -File passes one string.

.PARAMETER VariableFile
The installed file that -SetVariable's variables point at.

.PARAMETER SetValue
Machine environment variables to set to fixed values, as NAME=value.
Comma-separated, like -SetVariable, so a value cannot contain a comma.
Values are stored as plain strings (REG_SZ): %variables% are not expanded.

.EXAMPLE
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Invoke-PackagedTool.ps1 -Action Install -Name Terraform

.EXAMPLE
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\Invoke-PackagedTool.ps1 -Action Install -Name "CA Bundle" -NoPath -SetVariable REQUESTS_CA_BUNDLE,AWS_CA_BUNDLE -VariableFile ca-bundle.pem
#>
[CmdletBinding()]
param(
    [Parameter(Mandatory)][ValidateSet('Install', 'Uninstall')][string] $Action,
    # The start/end rule rejects '.', '..' and trailing dots or spaces, any of
    # which would point the recursive deletes below at the wrong folder.
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9]([A-Za-z0-9 ._-]*[A-Za-z0-9])?$')][string] $Name,
    [switch] $NoPath,
    [string[]] $SetVariable = @(),
    [ValidatePattern('^[A-Za-z0-9][A-Za-z0-9._-]*$')][string] $VariableFile,
    [string[]] $SetValue = @()
)

$ErrorActionPreference = 'Stop'

$root = Join-Path $env:ProgramW6432 'Makerland Packaged'
$installDir = Join-Path $root $Name
$stagingDir = Join-Path $root ".staging-$Name"
$environmentKey = 'SYSTEM\CurrentControlSet\Control\Session Manager\Environment'

Add-Type -Namespace MakerlandPackaged -Name NativeMethods -MemberDefinition @'
[DllImport("kernel32.dll", SetLastError = true, CharSet = CharSet.Unicode)]
public static extern bool MoveFileEx(string lpExistingFileName, string lpNewFileName, int dwFlags);
'@

function Get-NormalizedPathEntry([string] $Entry) {
    [Environment]::ExpandEnvironmentVariables($Entry.Trim().Trim('"')).TrimEnd('\')
}

# Delete a file, or if it is in use, rename it out of the way and have
# Windows delete it at the next restart.
function Remove-FileOrDefer([string] $Path) {
    try {
        Remove-Item -LiteralPath $Path -Force
    } catch {
        # A file moved aside by an earlier run is only scheduled again.
        if ($Path -like '*.old') {
            $aside = $Path
        } else {
            $aside = "$Path.$([guid]::NewGuid().ToString('N')).old"
            Rename-Item -LiteralPath $Path -NewName (Split-Path -Leaf $aside)
        }
        # MOVEFILE_DELAY_UNTIL_REBOOT
        if (-not [MakerlandPackaged.NativeMethods]::MoveFileEx($aside, $null, 4)) {
            throw "Could not schedule '$aside' for deletion at restart (error $([Runtime.InteropServices.Marshal]::GetLastWin32Error()))."
        }
        Write-Host "In use, moved aside until restart: $Path"
    }
}

# Empty a folder (files only; the package is flat) and remove it. If anything
# had to be deferred, the folder is removed at restart after its files.
function Remove-FolderOrDefer([string] $Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return }
    foreach ($item in @(Get-ChildItem -LiteralPath $Path -File -Force)) { Remove-FileOrDefer $item.FullName }
    if (Get-ChildItem -LiteralPath $Path -Force) {
        [void][MakerlandPackaged.NativeMethods]::MoveFileEx($Path, $null, 4)
    } else {
        Remove-Item -LiteralPath $Path -Force
    }
}

function Split-List([string[]] $List) {
    @($List | ForEach-Object { $_ -split ',' } | ForEach-Object { $_.Trim() } | Where-Object { $_ })
}

$variables = Split-List $SetVariable
if ($variables.Count -gt 0 -and -not $VariableFile) { throw '-SetVariable needs -VariableFile.' }
$variableTarget = if ($VariableFile) { Join-Path $installDir $VariableFile }

function Assert-VariableName([string] $Name) {
    if ($Name -notmatch '^[A-Za-z_][A-Za-z0-9_]*$' -or $Name -eq 'Path') { throw "'$Name' is not a variable this script may set." }
}

# Every machine variable this package owns, and the value it gives it.
# get_Keys()/get_Count() below, because a variable named Keys or Count would
# otherwise shadow the dictionary's own properties.
$variableValues = [ordered]@{}
foreach ($variable in $variables) {
    Assert-VariableName $variable
    $variableValues[$variable] = $variableTarget
}
foreach ($pair in (Split-List $SetValue)) {
    if ($pair -notmatch '^(?<name>[^=]+)=(?<value>.+)$') { throw "'$pair' is not NAME=value." }
    $variable = $Matches['name']
    $value = $Matches['value']
    Assert-VariableName $variable
    if ($variableValues.Contains($variable)) { throw "'$variable' is given more than once." }
    $variableValues[$variable] = $value
}

# Set (Install) or remove (Uninstall) the machine variables. Uninstall leaves
# a variable alone if something else has since changed it.
function Update-SystemVariable([string] $Mode) {
    if ($variableValues.get_Count() -eq 0) { return }
    $hklm = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', 'Registry64')
    try {
        $key = $hklm.OpenSubKey($environmentKey, $true)
        if (-not $key) { throw "Cannot open HKLM\$environmentKey for writing." }
        try {
            foreach ($variable in $variableValues.get_Keys()) {
                $value = $variableValues[$variable]
                $current = [string]$key.GetValue($variable, '', 'DoNotExpandEnvironmentNames')
                if ($Mode -eq 'Install' -and $current -ne $value) {
                    $key.SetValue($variable, $value, 'String')
                    Write-Host "Set $variable=$value (was '$current')."
                } elseif ($Mode -eq 'Uninstall' -and $current -eq $value) {
                    $key.DeleteValue($variable)
                    Write-Host "Removed $variable."
                }
            }
        } finally {
            $key.Close()
        }
    } finally {
        $hklm.Close()
    }
}

# Read-modify-write of the machine PATH. $Change gets the current entries and
# returns the new ones; nothing is written if they are unchanged.
function Update-SystemPath([scriptblock] $Change) {
    $mutex = New-Object System.Threading.Mutex($false, 'Global\Makerland-Packaged-SystemPath')
    $held = $false
    try {
        try {
            $held = $mutex.WaitOne([TimeSpan]::FromMinutes(5))
        } catch [System.Threading.AbandonedMutexException] {
            $held = $true   # the previous holder died; the registry is still consistent
        }
        if (-not $held) { throw 'Timed out waiting for another install to finish changing the system PATH.' }

        $hklm = [Microsoft.Win32.RegistryKey]::OpenBaseKey('LocalMachine', 'Registry64')
        try {
            $key = $hklm.OpenSubKey($environmentKey, $true)
            if (-not $key) { throw "Cannot open HKLM\$environmentKey for writing." }
            try {
                $current = [string]$key.GetValue('Path', '', 'DoNotExpandEnvironmentNames')
                $entries = @($current -split ';' | Where-Object { $_.Trim() })
                $updated = @(& $Change $entries)
                $new = $updated -join ';'
                if ($new -ne ($entries -join ';')) {
                    $key.SetValue('Path', $new, 'ExpandString')
                    Write-Host 'System PATH updated.'
                }
            } finally {
                $key.Close()
            }
        } finally {
            $hklm.Close()
        }
    } finally {
        if ($held) { $mutex.ReleaseMutex() }
        $mutex.Dispose()
    }
}

try {
    $target = Get-NormalizedPathEntry $installDir

    if ($Action -eq 'Install') {
        $payload = @(Get-ChildItem -LiteralPath $PSScriptRoot -File | Where-Object Name -ne $MyInvocation.MyCommand.Name)
        if ($payload.Count -eq 0) { throw 'The package holds no files to install.' }

        # Stage first: until the old files go, a failure here changes nothing.
        if (Test-Path -LiteralPath $stagingDir) { Remove-Item -LiteralPath $stagingDir -Recurse -Force }
        New-Item -ItemType Directory -Path $stagingDir -Force | Out-Null
        foreach ($item in $payload) { Copy-Item -LiteralPath $item.FullName -Destination $stagingDir -Force }

        # Replace, not merge, so a file a new release dropped does not linger.
        # Files already moved aside are left for the restart that deletes them.
        if (Test-Path -LiteralPath $installDir) {
            foreach ($item in @(Get-ChildItem -LiteralPath $installDir -File -Force | Where-Object Extension -ne '.old')) { Remove-FileOrDefer $item.FullName }
        } else {
            New-Item -ItemType Directory -Path $installDir -Force | Out-Null
        }
        foreach ($item in @(Get-ChildItem -LiteralPath $stagingDir -File)) {
            Move-Item -LiteralPath $item.FullName -Destination $installDir -Force
            Write-Host "Installed $(Join-Path $installDir $item.Name)"
        }
        Remove-Item -LiteralPath $stagingDir -Recurse -Force
        if ($variableTarget -and -not (Test-Path -LiteralPath $variableTarget)) { throw "The package has no '$VariableFile'." }

        if (-not $NoPath) {
            Update-SystemPath {
                param($entries)
                if (-not ($entries | Where-Object { (Get-NormalizedPathEntry $_) -eq $target })) { $installDir }
                $entries
            }
        }
        Update-SystemVariable Install
    } else {
        Update-SystemVariable Uninstall
        Remove-FolderOrDefer $installDir
        Write-Host "Removed $installDir"
        # Runs even with -NoPath, in case an earlier version added the entry.
        Update-SystemPath {
            param($entries)
            $entries | Where-Object { (Get-NormalizedPathEntry $_) -ne $target }
        }
        if ((Test-Path -LiteralPath $root) -and -not (Get-ChildItem -LiteralPath $root -Force)) {
            Remove-Item -LiteralPath $root -Force
        }
    }
    exit 0
} catch {
    Write-Error "$Action of '$Name' failed: $($_.Exception.Message)" -ErrorAction Continue
    exit 1
}
