[CmdletBinding()]
param(
    [ValidateSet('patch', 'minor', 'major', 'none')]
    [string]$Bump = 'patch',
    [string]$Repo = '',
    [string]$Notes = '',
    [switch]$Draft,
    [switch]$SkipBuild,
    [switch]$SkipGit,
    [switch]$NoRelease,
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot

function Read-Text([string]$path) {
    if (-not (Test-Path $path)) { throw "文件不存在：$path" }
    return [System.IO.File]::ReadAllText($path)
}

function Write-Text([string]$path, [string]$text) {
    $encoding = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($path, $text, $encoding)
}

function Get-CurrentVersion {
    $text = Read-Text (Join-Path $PSScriptRoot 'app\__init__.py')
    $match = [regex]::Match($text, "__version__\s*=\s*'([0-9]+)\.([0-9]+)\.([0-9]+)'")
    if (-not $match.Success) { throw '无法读取 app/__init__.py 的 __version__' }
    return @{
        Text  = '{0}.{1}.{2}' -f $match.Groups[1].Value, $match.Groups[2].Value, $match.Groups[3].Value
        Major = [int]$match.Groups[1].Value
        Minor = [int]$match.Groups[2].Value
        Patch = [int]$match.Groups[3].Value
    }
}

function Get-NextVersion($current, [string]$kind) {
    if ($kind -eq 'major') { return '{0}.0.0' -f ($current.Major + 1) }
    if ($kind -eq 'minor') { return '{0}.{1}.0' -f $current.Major, ($current.Minor + 1) }
    if ($kind -eq 'patch') { return '{0}.{1}.{2}' -f $current.Major, $current.Minor, ($current.Patch + 1) }
    return $current.Text
}

function Normalize-Repo([string]$value) {
    $text = "$value".Trim()
    if (-not $text) { return '' }
    if ($text -match 'github\.com[/:]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+?)(?:\.git)?/?$') {
        return '{0}/{1}' -f $Matches[1], $Matches[2]
    }
    if ($text -match '^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$') { return $text }
    throw "无法识别仓库地址：$value（请使用 owner/repo 或 https://github.com/owner/repo）"
}

$initPath = Join-Path $PSScriptRoot 'app\__init__.py'
$issPath = Join-Path $PSScriptRoot 'install.iss'
$updaterPath = Join-Path $PSScriptRoot 'app\integration\updater.py'

$current = Get-CurrentVersion
$version = Get-NextVersion $current $Bump
$tag = "v$version"

$repoValue = Normalize-Repo $Repo
if (-not $repoValue) {
    $updaterText = Read-Text $updaterPath
    $match = [regex]::Match($updaterText, "DEFAULT_UPDATE_SOURCE\s*=\s*'([^']*)'")
    if ($match.Success -and $match.Groups[1].Value) {
        $repoValue = Normalize-Repo $match.Groups[1].Value
    }
}
if (-not $repoValue) {
    $environmentRepo = [Environment]::GetEnvironmentVariable('GITHUB_REPOSITORY')
    if ($environmentRepo) { $repoValue = Normalize-Repo $environmentRepo }
}

Write-Host "当前版本：$($current.Text)"
Write-Host "目标版本：$version（tag $tag）"
if ($repoValue) { Write-Host "GitHub 仓库：$repoValue" }

if ($DryRun) {
    Write-Host 'DryRun：不修改文件、不打包、不创建 Release。'
    exit 0
}

$gitCommand = Get-Command git -ErrorAction SilentlyContinue
$isGitRepo = Test-Path (Join-Path $PSScriptRoot '.git')
if (-not $SkipGit -and $null -ne $gitCommand -and $isGitRepo) {
    $dirty = & git status --porcelain
    if ($dirty) {
        throw '工作区有未提交的修改。请先提交（或加 -SkipGit），避免发布的源码与安装包不一致。'
    }
}

if ($version -ne $current.Text) {
    $initText = Read-Text $initPath
    $initUpdated = [regex]::Replace($initText, "__version__\s*=\s*'[0-9]+\.[0-9]+\.[0-9]+'", "__version__ = '$version'")
    Write-Text $initPath $initUpdated

    $issText = Read-Text $issPath
    $issUpdated = [regex]::Replace($issText, '#define MyAppVersion "[0-9]+\.[0-9]+\.[0-9]+"', '#define MyAppVersion "' + $version + '"')
    Write-Text $issPath $issUpdated

    Write-Host "已更新 app/__init__.py 与 install.iss 到 $version"
} else {
    Write-Host '版本号未变化'
}

if ($repoValue) {
    $updaterText = Read-Text $updaterPath
    $updaterUpdated = [regex]::Replace($updaterText, "DEFAULT_UPDATE_SOURCE\s*=\s*'[^']*'", "DEFAULT_UPDATE_SOURCE = '$repoValue'")
    if ($updaterUpdated -ne $updaterText) {
        Write-Text $updaterPath $updaterUpdated
        Write-Host "默认更新源已写入：$repoValue"
    }
}

if (-not $SkipBuild) {
    Write-Host '开始打包…'
    & (Join-Path $PSScriptRoot 'build.ps1')
    if ($LASTEXITCODE -ne 0) { throw '打包失败' }
}

$installer = Join-Path $PSScriptRoot "installer\DeepcoinAlerter-Setup-$version.exe"

if (-not $SkipGit -and $null -ne $gitCommand -and $isGitRepo) {
    & git add app/__init__.py install.iss app/integration/updater.py build.ps1 release.ps1
    & git commit -m "release: $tag"
    if ($LASTEXITCODE -ne 0) { Write-Warning '没有可提交的版本变更，继续' }
    & git push
    if ($LASTEXITCODE -ne 0) {
        throw 'git push 失败：版本变更已在本地提交，请修复网络后手动 git push，再用 -Bump none 重试。'
    }
    $existingTag = & git tag --list $tag
    if (-not $existingTag) {
        & git tag $tag
        & git push origin $tag
        if ($LASTEXITCODE -ne 0) { Write-Warning '推送 tag 失败，gh 会尝试在默认分支上创建同名 tag' }
    }
} elseif (-not $SkipGit) {
    Write-Warning '当前目录不是 git 仓库或未安装 git，跳过提交与推送'
}

if ($NoRelease) {
    if (Test-Path $installer) {
        Write-Host "已跳过 GitHub Release（-NoRelease）。安装包：$installer"
    } else {
        Write-Host '已跳过 GitHub Release（-NoRelease）。本次未打包。'
    }
    exit 0
}

if (-not (Test-Path $installer)) { throw "找不到安装包：$installer" }
if (-not $repoValue) {
    throw '未指定 GitHub 仓库。请用 -Repo owner/repo 运行，或在 updater.py 的 DEFAULT_UPDATE_SOURCE 中填写。'
}

$ghCommand = Get-Command gh -ErrorAction SilentlyContinue
if ($null -eq $ghCommand) {
    Write-Warning '未找到 GitHub CLI（gh）。请安装并登录：winget install GitHub.cli；gh auth login'
    Write-Host "也可以手动执行：gh release create $tag `"$installer`" --repo $repoValue --title $tag --notes `"版本 $version`""
    exit 1
}

& gh auth status *> $null
if ($LASTEXITCODE -ne 0) { throw 'GitHub CLI 未登录，请先执行：gh auth login' }

$releaseNotes = $Notes
if (-not $releaseNotes) { $releaseNotes = "版本 $version" }
$arguments = @('release', 'create', $tag, $installer, '--repo', $repoValue, '--title', $tag, '--notes', $releaseNotes)
if ($Draft) { $arguments += '--draft' }

& gh @arguments
if ($LASTEXITCODE -ne 0) { throw '创建 GitHub Release 失败' }
Write-Host "Release 已创建：https://github.com/$repoValue/releases/tag/$tag"
