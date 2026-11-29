<#
.SYNOPSIS
  miniQMT Windows 环境一键引导（幂等，可重复运行）。

.DESCRIPTION
  1. 检查/安装 git（winget）
  2. 检查/安装 uv（官方安装脚本）
  3. 克隆或复用 miniQMT 仓库
  4. uv venv .venv --python <版本>
  5. uv pip install -r <requirements>
  6. 写 launcher.ini: ENV_TYPE=uv / UV_VENV_DIR=.venv / WORK_DIR=<Target>
  7. mqt.py init（.env 安全默认值、空股票池）
  8. mqt.py doctor

  不会安装券商客户端、不会创建账号配置、不会启动交易。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File bootstrap.ps1 -Target C:\github-repo\miniQMT
  powershell -ExecutionPolicy Bypass -File bootstrap.ps1 -Target C:\github-repo\miniQMT -IndexUrl https://pypi.tuna.tsinghua.edu.cn/simple
  powershell -ExecutionPolicy Bypass -File bootstrap.ps1 -DryRun
#>
param(
    [string]$Target = "C:\github-repo\miniQMT",
    [string]$Repo = "https://github.com/weihong-su/miniQMT",
    [string]$PythonVersion = "3.9",
    [string]$IndexUrl = "",
    [switch]$NoToken,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}

function Step([string]$msg) { Write-Host "`n==> $msg" -ForegroundColor Cyan }
function Info([string]$msg) { Write-Host "    $msg" }
function Warn([string]$msg) { Write-Host "    [WARN] $msg" -ForegroundColor Yellow }
function Run([string]$exe, [string[]]$argv) {
    Write-Host "    [RUN] $exe $($argv -join ' ')" -ForegroundColor DarkGray
    if ($DryRun) { return 0 }
    & $exe @argv | Out-Host
    return $LASTEXITCODE
}
function Refresh-Path {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user;$env:USERPROFILE\.local\bin;$env:USERPROFILE\.cargo\bin"
}
function Has([string]$name) { return [bool](Get-Command $name -ErrorAction SilentlyContinue) }

Step "1/8 检查 git"
if (Has "git") { Info (git --version) }
elseif (Has "winget") {
    Run "winget" @("install", "--id", "Git.Git", "-e", "--accept-package-agreements", "--accept-source-agreements") | Out-Null
    Refresh-Path
    if (-not (Has "git") -and -not $DryRun) { throw "git 安装后仍不可用，请重开 PowerShell 再运行本脚本" }
} else { throw "未找到 git 与 winget。请从 https://git-scm.com/download/win 安装 Git 后重试" }

Step "2/8 检查 uv"
if (Has "uv") { Info (uv --version) }
else {
    Info "安装 uv（https://astral.sh/uv/install.ps1）"
    if (-not $DryRun) {
        powershell -NoProfile -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
        Refresh-Path
    }
    if (-not (Has "uv") -and -not $DryRun) {
        if (Has "winget") { Run "winget" @("install", "--id", "astral-sh.uv", "-e") | Out-Null; Refresh-Path }
    }
    if (-not (Has "uv") -and -not $DryRun) { throw "uv 安装失败，请参考 https://docs.astral.sh/uv/ 手动安装" }
}

Step "3/8 仓库: $Target"
if (Test-Path (Join-Path $Target "main.py")) {
    Info "仓库已存在，跳过克隆（如需更新请用 mqt.py upgrade）"
} else {
    $parent = Split-Path $Target -Parent
    if (-not (Test-Path $parent) -and -not $DryRun) { New-Item -ItemType Directory -Path $parent | Out-Null }
    if ((Run "git" @("clone", $Repo, $Target)) -ne 0) { throw "git clone 失败（网络/代理问题？）" }
}
if (-not $DryRun) { Set-Location $Target }

$py = Join-Path $Target ".venv\Scripts\python.exe"
Step "4/8 Python 虚拟环境 (.venv, Python $PythonVersion)"
if (Test-Path $py) { Info "已存在: $py  $(& $py --version)" }
else { if ((Run "uv" @("venv", (Join-Path $Target ".venv"), "--python", $PythonVersion)) -ne 0) { throw "uv venv 失败" } }

Step "5/8 安装依赖"
$req = Join-Path $Target "utils\requirements.txt"
$iniPath = Join-Path $Target "launcher.ini"
if (Test-Path $iniPath) {
    $line = Select-String -Path $iniPath -Pattern "^REQUIREMENTS_FILE=(.+)$" | Select-Object -First 1
    if ($line) { $req = Join-Path $Target ($line.Matches[0].Groups[1].Value.Trim()) }
}
$uvArgs = @("pip", "install", "-r", $req, "--python", $py)
if ($IndexUrl) { $uvArgs += @("-i", $IndexUrl) }
if ((Run "uv" $uvArgs) -ne 0) { Warn "依赖安装未完全成功，可加 -IndexUrl 使用国内镜像后重试" }

Step "6/8 launcher.ini"
if (Test-Path $iniPath) {
    $text = Get-Content $iniPath -Raw -Encoding UTF8
    $new = $text -replace "(?m)^ENV_TYPE=.*$", "ENV_TYPE=uv" -replace "(?m)^UV_VENV_DIR=.*$", "UV_VENV_DIR=.venv" -replace "(?m)^WORK_DIR=.*$", ("WORK_DIR=" + $Target)
    if ($new -ne $text) {
        Info "更新 ENV_TYPE=uv / UV_VENV_DIR=.venv / WORK_DIR=$Target"
        if (-not $DryRun) {
            Copy-Item $iniPath "$iniPath.bak" -Force
            [IO.File]::WriteAllText($iniPath, $new, (New-Object System.Text.UTF8Encoding($false)))
        }
    } else { Info "无需修改" }
} else { Warn "未找到 launcher.ini（项目结构可能已变化），跳过" }

$mqt = Join-Path $Target "skills\miniqmt-toolkit\scripts\mqt.py"
Step "7/8 初始化本机配置（.env / stock_pool.json）"
$initArgs = @($mqt, "--root", $Target, "init", "--python", $py)
if (-not $NoToken) { $initArgs += "--token" }
Run $py $initArgs | Out-Null

Step "8/8 体检"
Run $py @($mqt, "--root", $Target, "doctor", "--sort") | Out-Null

Write-Host "`n完成。下一步：安装并登录券商 QMT（技能 miniqmt-broker-qmt），然后 mqt.py account add 生成账号配置。" -ForegroundColor Green
