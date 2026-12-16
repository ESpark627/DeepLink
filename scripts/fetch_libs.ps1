# DeepLink 依赖库下载脚本
# LibreHardwareMonitorLib + HidSharp + CoreCLR 兼容 shim + VB-CABLE 驱动包
# 用法: powershell -NoProfile -ExecutionPolicy Bypass -File scripts\fetch_libs.ps1
$ErrorActionPreference = 'Continue'
$root = Split-Path $PSScriptRoot -Parent
$lib = Join-Path $root 'lib'
$vendor = Join-Path $root 'scripts\vendor'
$vbcableDir = Join-Path $vendor 'vb-cable'
New-Item -ItemType Directory -Force -Path $lib | Out-Null
New-Item -ItemType Directory -Force -Path $vendor | Out-Null
New-Item -ItemType Directory -Force -Path $vbcableDir | Out-Null

function Get-NugetDll($name, $ver, $outname) {
    $target = Join-Path $lib $outname
    if (Test-Path $target) { "$outname 已存在"; return }
    try {
        Invoke-WebRequest -Uri "https://api.nuget.org/v3-flatcontainer/$name/$ver/$name.$ver.nupkg" -OutFile (Join-Path $lib "$name.nupkg") -UseBasicParsing -TimeoutSec 120
        Copy-Item (Join-Path $lib "$name.nupkg") (Join-Path $lib "$name.zip") -Force
        Expand-Archive (Join-Path $lib "$name.zip") -DestinationPath (Join-Path $lib "$name-pkg") -Force
        $dlls = Get-ChildItem (Join-Path $lib "$name-pkg") -Recurse -Filter "$outname" | Where-Object { $_.FullName -notmatch 'net4[0-9]|netstandard1|ref' }
        $pick = $dlls | Where-Object { $_.FullName -match 'netstandard2.0|net8.0' } | Select-Object -First 1
        if (!$pick) { $pick = $dlls | Select-Object -First 1 }
        if ($pick) { Copy-Item $pick.FullName $target -Force; "OK $outname" } else { "NO_DLL $outname" }
    } catch { "FAIL $outname : $($_.Exception.Message)" }
}

# ---------- LibreHardwareMonitorLib 0.9.4 ----------
Get-NugetDll 'librehardwaremonitorlib' '0.9.4' 'LibreHardwareMonitorLib.dll'

# ---------- HidSharp（LHM 依赖；2.1.2 404 则取最新稳定版） ----------
if (!(Test-Path (Join-Path $lib 'HidSharp.dll'))) {
    $hidVer = '2.1.2'
    $ok = $false
    try {
        Invoke-WebRequest -Uri "https://api.nuget.org/v3-flatcontainer/hidsharp/$hidVer/hidsharp.$hidVer.nupkg" -OutFile (Join-Path $lib 'hidsharp.nupkg') -UseBasicParsing -TimeoutSec 120
        $ok = $true
    } catch { "HidSharp $hidVer FAIL: $($_.Exception.Message)" }
    if (!$ok) {
        try {
            $idx = Invoke-RestMethod -Uri 'https://api.nuget.org/v3-flatcontainer/hidsharp/index.json' -TimeoutSec 120
            $last = $idx.versions | Where-Object { $_ -notmatch '-' } | Sort-Object { [version]$_ } | Select-Object -Last 1
            "HidSharp fallback: $last"
            Invoke-WebRequest -Uri "https://api.nuget.org/v3-flatcontainer/hidsharp/$last/hidsharp.$last.nupkg" -OutFile (Join-Path $lib 'hidsharp.nupkg') -UseBasicParsing -TimeoutSec 120
        } catch { "HidSharp fallback FAIL: $($_.Exception.Message)" }
    }
    if (Test-Path (Join-Path $lib 'hidsharp.nupkg')) {
        Copy-Item (Join-Path $lib 'hidsharp.nupkg') (Join-Path $lib 'hidsharp.zip') -Force
        Expand-Archive (Join-Path $lib 'hidsharp.zip') -DestinationPath (Join-Path $lib 'hidsharp') -Force
        Get-ChildItem (Join-Path $lib 'hidsharp') -Recurse -Filter 'HidSharp.dll' |
            ForEach-Object { Copy-Item $_.FullName $lib -Force }
    }
} else { 'HidSharp.dll 已存在' }

# ---------- CoreCLR 兼容 shim（.NET 8+ 下 LHM 必需） ----------
Get-NugetDll 'system.io.ports' '9.0.0' 'System.IO.Ports.dll'
Get-NugetDll 'system.management' '4.7.0' 'System.Management.dll'

# ---------- VB-CABLE 虚拟声卡驱动包 ----------
if (!(Test-Path (Join-Path $vbcableDir 'VBCABLE_Setup_x64.exe'))) {
    try {
        Invoke-WebRequest -Uri 'https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack43.zip' -OutFile (Join-Path $vbcableDir 'vbcable.zip') -UseBasicParsing -TimeoutSec 300
        Expand-Archive (Join-Path $vbcableDir 'vbcable.zip') -DestinationPath $vbcableDir -Force
        'VB-CABLE OK'
    } catch { "VB-CABLE FAIL: $($_.Exception.Message)" }
} else { 'VB-CABLE 已存在' }

'---- lib 目录 ----'
Get-ChildItem $lib -Filter '*.dll' | ForEach-Object Name
