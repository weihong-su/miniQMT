<#
.SYNOPSIS
  查找券商 QMT 客户端的 userdata_mini 目录（只读，不修改任何文件）。
.DESCRIPTION
  1. 先检查 scripts/_launcher.py 中 QMT_PATH_CANDIDATES 列出的常见路径（运行时读取，随项目更新）
  2. 再在所有本地磁盘的根目录下 3 层以内搜索名为 userdata_mini 的目录
  结果按最近修改时间倒序输出；最近修改的通常是正在使用的客户端。
.EXAMPLE
  powershell -ExecutionPolicy Bypass -File find_userdata_mini.ps1
  powershell -ExecutionPolicy Bypass -File find_userdata_mini.ps1 -Depth 4 -Json
#>
param(
    [int]$Depth = 3,
    [switch]$Json
)
$ErrorActionPreference = "SilentlyContinue"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

$found = @{}
$root = Resolve-Path (Join-Path $PSScriptRoot "..\..\..")
$launcher = Join-Path $root "scripts\_launcher.py"
if (Test-Path $launcher) {
    $text = Get-Content $launcher -Raw -Encoding UTF8
    $m = [regex]::Match($text, "QMT_PATH_CANDIDATES\s*=\s*\[(.*?)\]", "Singleline")
    if ($m.Success) {
        foreach ($c in [regex]::Matches($m.Groups[1].Value, 'r?"([^"]+)"')) {
            $p = $c.Groups[1].Value -replace "/", "\"
            if (Test-Path $p -PathType Container) { $found[(Resolve-Path $p).Path] = "launcher 候选" }
        }
    }
}

$drives = Get-PSDrive -PSProvider FileSystem | Where-Object { $_.Root -match '^[A-Z]:\\$' -and $_.Free -ne $null }
foreach ($d in $drives) {
    Get-ChildItem -Path $d.Root -Directory -Recurse -Depth $Depth -Filter "userdata_mini" -ErrorAction SilentlyContinue |
        ForEach-Object { if (-not $found.ContainsKey($_.FullName)) { $found[$_.FullName] = "磁盘搜索" } }
}

$rows = foreach ($k in $found.Keys) {
    $item = Get-Item $k
    $parent = Split-Path $k -Parent
    $exe = Get-ChildItem -Path (Join-Path $parent "bin.x64") -Filter "Xt*.exe" -ErrorAction SilentlyContinue | Select-Object -First 1
    [pscustomobject]@{
        Path         = ($k -replace "\\", "/")
        LastWrite    = $item.LastWriteTime.ToString("yyyy-MM-dd HH:mm")
        Source       = $found[$k]
        ClientExe    = if ($exe) { $exe.Name } else { "" }
    }
}
$rows = $rows | Sort-Object LastWrite -Descending
if ($Json) { $rows | ConvertTo-Json -Depth 3 }
elseif (-not $rows) { Write-Host "未找到 userdata_mini。请确认已安装券商 QMT 客户端，或用 -Depth 5 扩大搜索。" }
else { $rows | Format-Table -AutoSize }
