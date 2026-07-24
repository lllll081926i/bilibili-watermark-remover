#Requires -Version 5.1
# 哔哩哔哩漫画去水印 - 交互菜单
# 默认输出: 输入漫画文件夹「同级」的 output 目录
# 路径支持粘贴带双引号形式

[CmdletBinding()]
param(
    [string]$MangaDir = "",
    [ValidateSet("", "info", "gen-bg", "remove", "remove-png", "force-bg", "open-output", "open-review", "exit")]
    [string]$Action = ""
)

$ErrorActionPreference = "Stop"
try {
    [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    $OutputEncoding = [System.Text.Encoding]::UTF8
    chcp 65001 | Out-Null
} catch {}

$ScriptRoot = if ($PSScriptRoot) { $PSScriptRoot } else { Split-Path -Parent $MyInvocation.MyCommand.Path }
Set-Location -LiteralPath $ScriptRoot

function Write-Title {
    param([string]$Text)
    Write-Host ""
    Write-Host ("=" * 60) -ForegroundColor DarkCyan
    Write-Host ("  " + $Text) -ForegroundColor Cyan
    Write-Host ("=" * 60) -ForegroundColor DarkCyan
}
function Write-Info { param([string]$Text) Write-Host ("  " + $Text) -ForegroundColor Gray }
function Write-Ok   { param([string]$Text) Write-Host ("  [OK] " + $Text) -ForegroundColor Green }
function Write-Warn { param([string]$Text) Write-Host ("  [!] " + $Text) -ForegroundColor Yellow }
function Write-Err  { param([string]$Text) Write-Host ("  [X] " + $Text) -ForegroundColor Red }

function Strip-Quotes {
    param([string]$PathText)
    if ($null -eq $PathText) { return "" }
    $p = $PathText.Trim()
    if ($p.Length -ge 2) {
        $a = $p[0]
        $b = $p[$p.Length - 1]
        $dq = [char]34
        $sq = [char]39
        if ( (($a -eq $dq) -and ($b -eq $dq)) -or (($a -eq $sq) -and ($b -eq $sq)) ) {
            $p = $p.Substring(1, $p.Length - 2).Trim()
        }
    }
    return $p
}

function Read-PathInput {
    param(
        [string]$Prompt,
        [string]$Default = ""
    )
    if ($Default) {
        Write-Host ("  " + $Prompt + " [") -NoNewline
        Write-Host $Default -ForegroundColor DarkGray -NoNewline
        Write-Host "]: " -NoNewline
    } else {
        Write-Host ("  " + $Prompt + ": ") -NoNewline
    }
    $raw = Read-Host
    if ([string]::IsNullOrWhiteSpace($raw)) {
        return (Strip-Quotes $Default)
    }
    return (Strip-Quotes $raw)
}

function Get-DefaultOutputDir {
    param([string]$MangaPath)
    $resolved = (Resolve-Path -LiteralPath $MangaPath).Path
    $parent = Split-Path -Parent $resolved
    return (Join-Path $parent "output")
}

function Ensure-Uv {
    $uv = Get-Command uv -ErrorAction SilentlyContinue
    if (-not $uv) {
        $candidates = @(
            (Join-Path $env:USERPROFILE ".local\bin\uv.exe"),
            (Join-Path $env:USERPROFILE ".cargo\bin\uv.exe"),
            (Join-Path $env:LOCALAPPDATA "Programs\uv\uv.exe")
        )
        foreach ($c in $candidates) {
            if (Test-Path -LiteralPath $c) {
                $env:Path = ((Split-Path $c -Parent) + ";" + $env:Path)
                $uv = Get-Command uv -ErrorAction SilentlyContinue
                if ($uv) { break }
            }
        }
    }
    if (-not $uv) {
        Write-Err "未找到 uv，请先安装: https://docs.astral.sh/uv/"
        return $false
    }
    return $true
}

function Ensure-Project {
    $pyproject = Join-Path $ScriptRoot "pyproject.toml"
    if (-not (Test-Path -LiteralPath $pyproject)) {
        Write-Err ("不是项目根目录: " + $ScriptRoot)
        return $false
    }
    $venv = Join-Path $ScriptRoot ".venv"
    if (-not (Test-Path -LiteralPath $venv)) {
        Write-Warn "未检测到 .venv，正在 uv sync ..."
        & uv sync
        if ($LASTEXITCODE -ne 0) {
            Write-Err "uv sync 失败"
            return $false
        }
    }
    return $true
}

function Invoke-BiliWm {
    param([string[]]$ArgsList)
    Write-Host ""
    Write-Info ("执行: uv run bili-wm " + ($ArgsList -join " "))
    Write-Host ""
    # 不捕获输出，让 Python rich 进度条直接显示（类 tqdm）
    & uv run bili-wm @ArgsList
    $code = $LASTEXITCODE
    Write-Host ""
    if ($code -eq 0) {
        Write-Ok ("完成 exit=" + $code)
    } else {
        Write-Err ("退出码 " + $code)
    }
    return $code
}

function Show-Config {
    param($Manga, $Output, $Workers, $Format, $ForceBg, $MaxDepth)
    Write-Host ""
    Write-Host "  当前配置" -ForegroundColor Cyan
    Write-Host "  --------"
    Write-Info ("漫画目录 : " + $Manga)
    Write-Info ("输出目录 : " + $Output + "  (默认=输入同级\output)")
    Write-Info ("格式     : " + $Format)
    Write-Info ("线程数   : " + $Workers)
    Write-Info ("强制背景 : " + $ForceBg)
    $depthText = if ($MaxDepth -eq 0) { "不限制" } else { "$MaxDepth" }
    Write-Info ("扫描深度 : " + $depthText)
    Write-Info ("项目目录 : " + $ScriptRoot)
}

function Show-Menu {
    Write-Title "哔哩哔哩漫画去水印  bili-wm"
    Write-Host "  1) 设置漫画目录（支持带双引号路径）"
    Write-Host "  2) 查看尺寸统计            (info)"
    Write-Host "  3) 生成/复用背景水印图      (gen-bg)"
    Write-Host "  4) 去水印 -> JPG（默认）"
    Write-Host "  5) 去水印 -> PNG"
    Write-Host "  6) 强制重建背景后去水印 JPG"
    Write-Host "  7) 打开输出目录"
    Write-Host "  8) 打开 review 报告目录"
    Write-Host "  9) 高级选项（线程/深度/输出路径）"
    Write-Host "  0) 退出"
    Write-Host ""
    Write-Host "  说明: 默认输出 = 漫画文件夹上一级下的 output\" -ForegroundColor DarkGray
    Write-Host "        例 D:\漫画\疯狂山脉 -> D:\漫画\output" -ForegroundColor DarkGray
    Write-Host "        运行时显示进度条；可疑页在 output\review\" -ForegroundColor DarkGray
    Write-Host ""
}

$state = @{
    MangaDir  = ""
    OutputDir = ""
    Workers   = 4
    Format    = "jpeg"
    ForceBg   = $false
    MaxDepth  = 0
}

if ($MangaDir) {
    $state.MangaDir = Strip-Quotes $MangaDir
}

function Refresh-OutputDefault {
    if ($state.MangaDir -and (Test-Path -LiteralPath $state.MangaDir)) {
        $state.OutputDir = Get-DefaultOutputDir $state.MangaDir
    }
}

if ($state.MangaDir) { Refresh-OutputDefault }

function Require-Manga {
    if (-not $state.MangaDir) {
        Write-Warn "尚未设置漫画目录。"
        $p = Read-PathInput "请输入漫画文件夹路径（可带双引号）"
        if (-not $p) { Write-Err "已取消"; return $false }
        $state.MangaDir = $p
    }
    if (-not (Test-Path -LiteralPath $state.MangaDir)) {
        Write-Err ("目录不存在: " + $state.MangaDir)
        $state.MangaDir = ""
        return $false
    }
    if (-not $state.OutputDir) {
        Refresh-OutputDefault
    }
    return $true
}

function Do-Info {
    if (-not (Require-Manga)) { return }
    [void](Invoke-BiliWm @("info", $state.MangaDir, "--max-depth", "$($state.MaxDepth)"))
}

function Do-GenBg {
    if (-not (Require-Manga)) { return }
    $depth = $state.MaxDepth
    if ($depth -eq 0) { $depth = 2 }
    $argList = @(
        "gen-bg", $state.MangaDir,
        "-o", $ScriptRoot,
        "--max-depth", "$depth",
        "-j", "$($state.Workers)"
    )
    if ($state.ForceBg) { $argList += "--force" }
    [void](Invoke-BiliWm $argList)
}

function Do-Remove {
    param(
        [string]$Format = "jpeg",
        [switch]$ForceBg
    )
    if (-not (Require-Manga)) { return }
    Show-Config $state.MangaDir $state.OutputDir $state.Workers $Format $ForceBg.IsPresent $state.MaxDepth
    Write-Host ""
    Write-Host "  进度条将显示在下方（Python rich / 类 tqdm）..." -ForegroundColor DarkGray
    $review = Join-Path $state.OutputDir "review"
    $argList = @(
        "remove", $state.MangaDir,
        "-o", $state.OutputDir,
        "--bg-base", $ScriptRoot,
        "-f", $Format,
        "-j", "$($state.Workers)",
        "--max-depth", "$($state.MaxDepth)",
        "--review-dir", $review
    )
    if ($ForceBg) { $argList += "--force-bg" }
    [void](Invoke-BiliWm $argList)
    Write-Info ("输出: " + $state.OutputDir)
    Write-Info ("复核: " + $review)
}

function Do-Open {
    param([string]$Path)
    if (-not $Path -or -not (Test-Path -LiteralPath $Path)) {
        Write-Warn ("目录不存在: " + $Path)
        return
    }
    Start-Process explorer.exe -ArgumentList @($Path)
    Write-Ok ("已打开: " + $Path)
}

function Do-Advanced {
    Write-Title "高级选项"
    $w = Read-PathInput "线程数 -j" "$($state.Workers)"
    if ($w -match '^\d+$' -and [int]$w -ge 1) { $state.Workers = [int]$w }

    $d = Read-PathInput "扫描深度 max-depth (0=不限制)" "$($state.MaxDepth)"
    if ($d -match '^\d+$') { $state.MaxDepth = [int]$d }

    $o = Read-PathInput "输出目录（回车保持默认 同级\output）" $state.OutputDir
    if ($o) { $state.OutputDir = Strip-Quotes $o }

    $fb = Read-PathInput "默认强制重建背景 y/N" "N"
    $state.ForceBg = ($fb -match '^[yY]')

    Write-Ok "已更新"
    Show-Config $state.MangaDir $state.OutputDir $state.Workers $state.Format $state.ForceBg $state.MaxDepth
}

Write-Title "哔哩哔哩漫画去水印"
Write-Info ("项目: " + $ScriptRoot)

if (-not (Ensure-Uv)) { exit 1 }
if (-not (Ensure-Project)) { exit 1 }
Write-Ok "uv / 项目环境就绪"

if ($Action) {
    if ($Action -eq "exit") { exit 0 }
    if (-not $state.MangaDir) {
        Write-Err "非交互模式请使用 -MangaDir 指定目录"
        exit 2
    }
    if (-not (Test-Path -LiteralPath $state.MangaDir)) {
        Write-Err ("目录不存在: " + $state.MangaDir)
        exit 2
    }
    Refresh-OutputDefault
    switch ($Action) {
        "info"        { Do-Info }
        "gen-bg"      { Do-GenBg }
        "remove"      { Do-Remove -Format "jpeg" }
        "remove-png"  { Do-Remove -Format "png" }
        "force-bg"    { Do-Remove -Format "jpeg" -ForceBg }
        "open-output" { Do-Open $state.OutputDir }
        "open-review" { Do-Open (Join-Path $state.OutputDir "review") }
    }
    exit $LASTEXITCODE
}

while ($true) {
    Show-Menu
    if ($state.MangaDir) {
        Show-Config $state.MangaDir $state.OutputDir $state.Workers $state.Format $state.ForceBg $state.MaxDepth
    } else {
        Write-Warn "尚未设置漫画目录，请先选 1"
    }
    Write-Host ""
    Write-Host "  请选择 [0-9]: " -NoNewline
    $choice = Read-Host

    switch ($choice) {
        "1" {
            $p = Read-PathInput "漫画文件夹路径（可粘贴带双引号路径）" $state.MangaDir
            if (-not $p) { Write-Warn "未输入"; break }
            if (-not (Test-Path -LiteralPath $p)) {
                Write-Err ("目录不存在: " + $p)
                break
            }
            $state.MangaDir = (Resolve-Path -LiteralPath $p).Path
            Refresh-OutputDefault
            Write-Ok ("漫画目录: " + $state.MangaDir)
            Write-Ok ("输出目录: " + $state.OutputDir + "  (输入同级\output)")
        }
        "2" { Do-Info }
        "3" { Do-GenBg }
        "4" { Do-Remove -Format "jpeg" }
        "5" { Do-Remove -Format "png" }
        "6" { Do-Remove -Format "jpeg" -ForceBg }
        "7" { if (Require-Manga) { Do-Open $state.OutputDir } }
        "8" { if (Require-Manga) { Do-Open (Join-Path $state.OutputDir "review") } }
        "9" { Do-Advanced }
        "0" { Write-Info "再见"; exit 0 }
        default { Write-Warn ("无效选项: " + $choice) }
    }

    Write-Host ""
    Write-Host "  按 Enter 返回菜单..." -ForegroundColor DarkGray
    [void][System.Console]::ReadLine()
}
