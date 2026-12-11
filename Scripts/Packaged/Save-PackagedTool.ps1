<#
.SYNOPSIS
Builds the package folder for a single-executable tool. Runs on the packaging
agent, from a recipe's downloadScript.

.DESCRIPTION
Downloads the release, checks it against the publisher's SHA-256 checksum
and, when -Signer is given, the files' Authenticode signatures,
takes the named file(s) out of it (from anywhere in a .zip, or the download
itself when it is not an archive) and copies them, with
Invoke-PackagedTool.ps1, into the package folder. The device side of the
package is Invoke-PackagedTool.ps1.

.PARAMETER Url
The release download: a .zip or .whl, or the executable itself.

.PARAMETER ChecksumUrl
The publisher's checksum file. Either "<sha256>  <file name>" lines (as many
as it likes) or a bare hash.

.PARAMETER Sha256
The expected SHA-256, for publishers that give it in release metadata (PyPI)
rather than a checksum file. Use this or -ChecksumUrl.

.PARAMETER File
The file(s) the package installs. For an archive, names looked up anywhere in
it. For a bare executable, the single name to save it as.

.PARAMETER Signer
Optional. The publisher every packaged file must carry a valid Authenticode
signature from, matched against the signing certificate's name (for
example 'HashiCorp, Inc.'). The checksum file comes from the same place as
the download, so it proves the file arrived intact, not who published it;
the signature does. Leave it out for publishers that do not sign.

.PARAMETER Destination
The package folder: the recipe's build space, which is the current location
when the engine runs downloadScript.

.EXAMPLE
& "$Scripts\Packaged\Save-PackagedTool.ps1" -Url $url -ChecksumUrl $checksumUrl -File terraform.exe
#>
[CmdletBinding(DefaultParameterSetName = 'ChecksumUrl')]
param(
    [Parameter(Mandatory)][string] $Url,
    [Parameter(Mandatory, ParameterSetName = 'ChecksumUrl')][string] $ChecksumUrl,
    [Parameter(Mandatory, ParameterSetName = 'Sha256')][ValidatePattern('^[0-9a-fA-F]{64}$')][string] $Sha256,
    [Parameter(Mandatory)][string[]] $File,
    [string] $Signer,
    [string] $Destination = (Get-Location).Path
)

$ErrorActionPreference = 'Stop'

$work = Join-Path ([IO.Path]::GetTempPath()) "MakerlandPackaged-$([guid]::NewGuid())"
New-Item -ItemType Directory -Path $work | Out-Null
try {
    $downloadName = [IO.Path]::GetFileName(([Uri]$Url).AbsolutePath)
    $download = Join-Path $work $downloadName
    Start-BitsTransfer -Source $Url -Destination $download

    if ($Sha256) {
        $expected = $Sha256
    } else {
        $sums = (Invoke-WebRequest -Uri $ChecksumUrl -UseBasicParsing).Content
        if ($sums -is [byte[]]) { $sums = [Text.Encoding]::UTF8.GetString($sums) }
        $expected = $null
        foreach ($line in ($sums -split "`r?`n")) {
            if ($line -match '^\s*(?<hash>[0-9a-fA-F]{64})\s+\*?(?<name>\S+)\s*$' -and $Matches['name'] -eq $downloadName) {
                $expected = $Matches['hash']
                break
            }
        }
        if (-not $expected -and $sums.Trim() -match '^[0-9a-fA-F]{64}$') { $expected = $sums.Trim() }
        if (-not $expected) { throw "No SHA-256 for '$downloadName' in $ChecksumUrl." }
    }

    $actual = (Get-FileHash -LiteralPath $download -Algorithm SHA256).Hash
    if ($actual -ne $expected) { throw "SHA-256 mismatch for '$downloadName': expected $expected, got $actual." }
    Write-Host "Verified $downloadName ($actual)."

    if ($downloadName -like '*.zip' -or $downloadName -like '*.whl') {
        # ZipFile rather than Expand-Archive, which refuses any extension but .zip.
        $extracted = Join-Path $work 'extracted'
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        [IO.Compression.ZipFile]::ExtractToDirectory($download, $extracted)
        foreach ($name in $File) {
            $found = @(Get-ChildItem -LiteralPath $extracted -Recurse -File | Where-Object Name -eq $name)
            if ($found.Count -ne 1) { throw "Expected one '$name' in '$downloadName', found $($found.Count)." }
            Copy-Item -LiteralPath $found[0].FullName -Destination (Join-Path $Destination $name) -Force
        }
    } else {
        if ($File.Count -ne 1) { throw "A download that is not a .zip is a single file; got $($File.Count) names." }
        Copy-Item -LiteralPath $download -Destination (Join-Path $Destination $File[0]) -Force
    }

    if ($Signer) {
        foreach ($name in $File) {
            $signature = Get-AuthenticodeSignature -LiteralPath (Join-Path $Destination $name)
            $signedBy = if ($signature.SignerCertificate) { $signature.SignerCertificate.GetNameInfo('SimpleName', $false) }
            if ($signature.Status -ne 'Valid' -or $signedBy -ne $Signer) {
                throw "'$name' is not validly signed by '$Signer' (status $($signature.Status), signer '$signedBy')."
            }
            Write-Host "Signature valid: $name, signed by $signedBy."
        }
    }

    Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Invoke-PackagedTool.ps1') -Destination $Destination -Force
} finally {
    Remove-Item -LiteralPath $work -Recurse -Force -ErrorAction SilentlyContinue
}
