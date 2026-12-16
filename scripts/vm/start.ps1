# Use an existing Linux distribution running under WSL2. No machine settings change.
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$Distribution,
      [Parameter(Mandatory=$true)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ExpectedSha256,
      [Parameter(Mandatory=$true)][string]$Archive)
$ErrorActionPreference = 'Stop'
$archivePath = (Resolve-Path -LiteralPath $Archive).ProviderPath
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $archivePath).Hash -ne $ExpectedSha256) { throw 'Archive checksum mismatch.' }
$linuxArchive = & wsl.exe --distribution $Distribution --exec wslpath -a -u $archivePath
if ($LASTEXITCODE -ne 0 -or !$linuxArchive) { throw 'WSL2 cannot locate the archive.' }
$command = @'
set -euo pipefail
umask 077
d=$(mktemp -d "$HOME/studio-XXXXXXXX")
cd "$d"
echo "$d"
cp -- "$1" package.tar.gz
printf '%s  package.tar.gz\n' "$2" | sha256sum -c -
tar -xzf package.tar.gz
exec bash studio-kit/start.sh "$d/work"
'@
$command.Replace("`r", "") + "`n" | & wsl.exe --distribution $Distribution --exec bash -s -- $linuxArchive ($ExpectedSha256.ToLowerInvariant())
if ($LASTEXITCODE -ne 0) { throw "VM checks ended with status $LASTEXITCODE. See the printed private directory and START.md." }
