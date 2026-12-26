param([Parameter(Mandatory=$true)][string]$Output)
$ErrorActionPreference="Stop"
$fx="$env:windir\Microsoft.NET\Framework64\v4.0.30319"
$win="$env:windir\System32\WinMetadata"
$refs=@("$fx\System.Runtime.dll","$fx\System.Runtime.WindowsRuntime.dll",
        "$fx\System.Runtime.InteropServices.WindowsRuntime.dll","$fx\System.Collections.dll",
        "$fx\System.Threading.Tasks.dll","$win\Windows.Foundation.winmd",
        "$win\Windows.Media.winmd","$win\Windows.Graphics.winmd","$win\Windows.Storage.winmd",
        "$win\Windows.UI.winmd") | ForEach-Object {"/reference:$_"}
$source=(Resolve-Path -LiteralPath "$PSScriptRoot\..\native\Frames.cs").Path
& "$fx\csc.exe" /nologo /utf8output /target:exe /platform:x64 /optimize+ /debug- "/out:$Output" @refs $source
if ($LASTEXITCODE) {throw "Cannot compile the Windows media helper."}
