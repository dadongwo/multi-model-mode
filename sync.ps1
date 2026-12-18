param(
    [Parameter(Position = 0)]
    [ValidateSet("install", "pull-local", "test", "status")]
    [string]$Action = "status",

    [switch]$SkipHooks
)

$ErrorActionPreference = "Stop"
$RepoRoot = Split-Path -Parent $MyInvocation.MyCommand.Path
$RepoSkill = Join-Path $RepoRoot "skills\multi-model-mode"
$RepoRule = Join-Path $RepoRoot "rules\machine-safety.md"

$LocalConfigRoot = Join-Path $HOME ".gemini\config"
$LocalSkill = Join-Path $LocalConfigRoot "skills\multi-model-mode"
$LocalRule = Join-Path $LocalConfigRoot "rules\machine-safety.md"
$BackupBase = Join-Path $HOME "Backups"

function Copy-TreeClean {
    param([string]$Src, [string]$Dst)
    New-Item -ItemType Directory -Force -Path $Dst | Out-Null
    Get-ChildItem -Path $Src -Recurse -File | Where-Object {
        $_.FullName -notmatch '__pycache__' -and $_.Extension -notin @('.pyc', '.pyo')
    } | ForEach-Object {
        $rel = $_.FullName.Substring($Src.Length + 1)
        $target = Join-Path $Dst $rel
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $target) | Out-Null
        Copy-Item -Path $_.FullName -Destination $target -Force
    }
}

function Invoke-PrivacyCheck {
    param([string]$RootDir)
    $files = Get-ChildItem -Path $RootDir -Recurse -File | Where-Object {
        $_.FullName -notmatch '[\\/]\.git[\\/]' -and $_.FullName -notmatch '__pycache__' -and $_.Name -notin @('sync.ps1', 'sync.sh')
    }
    $pattern = 'sk-[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]+|ghp_[A-Za-z0-9]+|AIza[0-9A-Za-z\-_]{20,}|agt_codex_(?!dummy|test|fake|DO_NOT_LEAK|example|placeholder|leak_should)[A-Za-z0-9._-]{24,}|adm_sc_(?!dummy|test|fake|FAKE|example|placeholder)[A-Za-z0-9._-]{24,}|@(?:qq|gmail|163|2925)\.com|ddwapi|dpdns\.org|C:\\Users\\(?!demo\b|username\b|<)[^\\"\x27\s]+'
    $hits = Select-String -Path $files.FullName -Pattern $pattern
    if ($hits) {
        Write-Warning "Privacy check flagged potential personal paths/secrets (matched content omitted for safety):"
        $hits | ForEach-Object { Write-Warning "  $($_.Filename):$($_.LineNumber)" }
        return $false
    }
    Write-Host "[privacy] Clean (no personal paths or tokens detected)." -ForegroundColor Green
    return $true
}

switch ($Action) {
    "install" {
        $ts = Get-Date -Format "yyyyMMdd-HHmmss"
        $bakDir = Join-Path $BackupBase "multi-model-mode-sync-$ts"
        if ((Test-Path $LocalSkill) -or (Test-Path $LocalRule)) {
            New-Item -ItemType Directory -Force -Path $bakDir | Out-Null
            if (Test-Path $LocalSkill) {
                Copy-TreeClean -Src $LocalSkill -Dst (Join-Path $bakDir "skills\multi-model-mode")
            }
            if (Test-Path $LocalRule) {
                New-Item -ItemType Directory -Force -Path (Join-Path $bakDir "rules") | Out-Null
                Copy-Item -Path $LocalRule -Destination (Join-Path $bakDir "rules\machine-safety.md") -Force
            }
            Write-Host "[backup] Backed up existing local files to $bakDir"
        }

        Copy-TreeClean -Src $RepoSkill -Dst $LocalSkill
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $LocalRule) | Out-Null
        Copy-Item -Path $RepoRule -Destination $LocalRule -Force
        Write-Host "[install] Installed skill -> $LocalSkill"
        Write-Host "[install] Installed rule  -> $LocalRule"

        if (-not $SkipHooks) {
            $mmmCmd = Join-Path $LocalSkill "scripts\mmm-block.cmd"
            if (Test-Path $mmmCmd) {
                & $mmmCmd install-hooks
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            }
        }
        Write-Host "[done] Installation complete." -ForegroundColor Green
    }
    "pull-local" {
        if (-not (Test-Path $LocalSkill)) { throw "Local skill not found: $LocalSkill" }
        Copy-TreeClean -Src $LocalSkill -Dst $RepoSkill
        if (Test-Path $LocalRule) {
            Copy-Item -Path $LocalRule -Destination $RepoRule -Force
        }
        Write-Host "[pull-local] Synced local skill & rule into repo."
        $ok = Invoke-PrivacyCheck -RootDir $RepoRoot
        if (-not $ok) {
            Write-Warning "Review flagged lines above before git commit / push."
        }
        git -C $RepoRoot status -s
    }
    "test" {
        $testsDir = Join-Path $RepoSkill "scripts\tests"
        $tmpUiDir = Join-Path ([System.IO.Path]::GetTempPath()) ("mmm-live-ui-test-" + [guid]::NewGuid().ToString("N"))
        New-Item -ItemType Directory -Force -Path $tmpUiDir | Out-Null
        $prevUiDir = $env:MMM_ORCA_UI_DIR
        $prevTestMode = $env:MMM_TEST_MODE
        $env:MMM_ORCA_UI_DIR = $tmpUiDir
        $env:MMM_TEST_MODE = "1"
        $testExit = 1
        try {
            python -m unittest discover -s $testsDir -p "test_*.py" -v
            $testExit = $LASTEXITCODE
        } finally {
            if ($null -eq $prevUiDir) {
                [Environment]::SetEnvironmentVariable("MMM_ORCA_UI_DIR", $null, "Process")
            } else {
                $env:MMM_ORCA_UI_DIR = $prevUiDir
            }
            if ($null -eq $prevTestMode) {
                [Environment]::SetEnvironmentVariable("MMM_TEST_MODE", $null, "Process")
            } else {
                $env:MMM_TEST_MODE = $prevTestMode
            }
            if (Test-Path $tmpUiDir) {
                [System.IO.Directory]::Delete($tmpUiDir, $true)
            }
        }
        exit $testExit
    }
    "status" {
        Write-Host "Repo root:   $RepoRoot"
        Write-Host "Local skill: $LocalSkill (exists=$(Test-Path $LocalSkill))"
        Write-Host "Local rule:  $LocalRule (exists=$(Test-Path $LocalRule))"
        Write-Host ""
        Write-Host "Usage:"
        Write-Host "  .\sync.ps1 install     # Backup local config, install skill + rule + Git hooks"
        Write-Host "  .\sync.ps1 pull-local  # Sync local edits back into this Git repo + privacy scan"
        Write-Host "  .\sync.ps1 test        # Run all regression tests (test_*.py)"
    }
}
