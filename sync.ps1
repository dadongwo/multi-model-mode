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
$AgentsSkill = Join-Path $HOME ".agents\skills\multi-model-mode"
$BackupBase = Join-Path $HOME "Backups"

function Get-ItemNoFollow {
    param([string]$Path)
    try {
        return Get-Item -LiteralPath $Path -Force -ErrorAction Stop
    } catch {
        return $null
    }
}

function Resolve-FullPhysicalPath {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return "" }
    $full = [System.IO.Path]::GetFullPath($Path)
    if (Get-Command python -ErrorAction SilentlyContinue) {
        $resolved = (& python -c "import os,sys; print(os.path.realpath(sys.argv[1]))" $full 2>$null)
        if ($LASTEXITCODE -eq 0 -and -not [string]::IsNullOrWhiteSpace($resolved)) {
            return ([System.IO.Path]::GetFullPath($resolved.Trim())).TrimEnd('\', '/')
        }
    }
    # Pure .NET ancestor-by-ancestor fallback resolving every intermediate and leaf junction/symlink
    cur = $full
    for ($hop = 0; $hop -lt 32; $hop++) {
        $root = [System.IO.Path]::GetPathRoot($cur)
        $rest = $cur.Substring($root.Length)
        $segs = @($rest -split '[\\/]+' | Where-Object { $_ -ne '' })
        $acc = $root.TrimEnd('\', '/')
        if ($acc.Length -eq 2 -and $acc[1] -eq ':') { $acc += '\' }
        $restarted = $false
        for ($i = 0; $i -lt $segs.Count; $i++) {
            $acc = Join-Path $acc $segs[$i]
            $it = Get-ItemNoFollow -Path $acc
            if ($null -ne $it -and $it.LinkType) {
                $rawTarget = ($it.Target | Select-Object -First 1)
                if ($rawTarget) {
                    if (-not [System.IO.Path]::IsPathRooted($rawTarget)) {
                        $rawTarget = Join-Path (Split-Path -Parent $acc) $rawTarget
                    }
                    $tail = if ($i + 1 -lt $segs.Count) { ($segs[($i + 1)..($segs.Count - 1)] -join '\') } else { "" }
                    $cur = if ($tail) { [System.IO.Path]::GetFullPath((Join-Path $rawTarget $tail)) } else { [System.IO.Path]::GetFullPath($rawTarget) }
                    $restarted = $true
                    break
                }
            }
        }
        if (-not $restarted) {
            return ([System.IO.Path]::GetFullPath($cur)).TrimEnd('\', '/')
        }
    }
    return ([System.IO.Path]::GetFullPath($cur)).TrimEnd('\', '/')
}

function Assert-SafeRegularFilePath {
    param([string]$FilePath, [string]$Label)
    $parent = Split-Path -Parent $FilePath
    $cur = [System.IO.Path]::GetFullPath($parent)
    $root = [System.IO.Path]::GetPathRoot($cur)
    $rest = $cur.Substring($root.Length)
    $segs = @($rest -split '[\\/]+' | Where-Object { $_ -ne '' })
    $acc = $root.TrimEnd('\', '/')
    if ($acc.Length -eq 2 -and $acc[1] -eq ':') { $acc += '\' }
    foreach ($seg in $segs) {
        $acc = Join-Path $acc $seg
        $pit = Get-ItemNoFollow -Path $acc
        if ($null -ne $pit -and $pit.LinkType) {
            throw "[safety] Refusing rule file copy: $Label parent contains a $($pit.LinkType): $acc"
        }
    }
    $fit = Get-ItemNoFollow -Path $FilePath
    if ($null -ne $fit) {
        if ($fit.LinkType) {
            throw "[safety] Refusing rule file copy: $Label is a $($fit.LinkType): $FilePath"
        }
        if ($fit.PSIsContainer) {
            throw "[safety] Refusing rule file copy: $Label is a directory, not a file: $FilePath"
        }
    }
}

function Test-PathOverlap {
    param([string]$PathA, [string]$PathB)
    if ([string]::IsNullOrWhiteSpace($PathA) -or [string]::IsNullOrWhiteSpace($PathB)) { return $false }
    $a = $PathA.TrimEnd('\', '/')
    $b = $PathB.TrimEnd('\', '/')
    if ($a -ieq $b) { return $true }
    if ($a.StartsWith($b + '\', [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    if ($b.StartsWith($a + '\', [System.StringComparison]::OrdinalIgnoreCase)) { return $true }
    return $false
}

function Assert-NoSymlinksInTree {
    param([string]$RootDir, [string]$Label)
    $rootItem = Get-ItemNoFollow -Path $RootDir
    if ($null -eq $rootItem) { return }
    if ($rootItem.LinkType) {
        throw "[safety] Refusing operation: $Label root is a $($rootItem.LinkType): $RootDir"
    }
    $stack = New-Object System.Collections.Generic.Stack[string]
    $stack.Push($RootDir)
    while ($stack.Count -gt 0) {
        $cur = $stack.Pop()
        foreach ($child in (Get-ChildItem -LiteralPath $cur -Force -ErrorAction Stop)) {
            if ($child.Name -eq '__pycache__') { continue }
            if ($child.LinkType) {
                throw "[safety] Refusing operation: $Label contains a $($child.LinkType) entry (prevents missed backup or target overwrite): $($child.FullName)"
            }
            if ($child.PSIsContainer) {
                $stack.Push($child.FullName)
            }
        }
    }
}

function New-UniqueBackupDir {
    param([string]$Prefix)
    $ts = Get-Date -Format "yyyyMMdd-HHmmss-fff"
    $rand = ([guid]::NewGuid().ToString("N")).Substring(0, 6)
    return Join-Path $BackupBase "$Prefix-$ts-$rand"
}

function Copy-TreeClean {
    param([string]$Src, [string]$Dst)
    Assert-NoSymlinksInTree -RootDir $Src -Label "source"
    Assert-NoSymlinksInTree -RootDir $Dst -Label "destination"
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
    $pattern = 'sk-[A-Za-z0-9]{20,}|gho_[A-Za-z0-9]+|ghp_[A-Za-z0-9]+|AIza[0-9A-Za-z\-_]{20,}|agt_codex_(?!dummy|test|fake|DO_NOT_LEAK|example|placeholder|leak_should)[A-Za-z0-9._-]{24,}|adm_sc_(?!dummy|test|fake|FAKE|example|placeholder)[A-Za-z0-9._-]{24,}|@(?:qq|gmail|163|2925)\.com|ddwapi|dpdns\.org|C:[\\/]Users[\\/](?!demo\b|username\b|secret\b|<)[^\\/"\x27\s]+'
    $hits = Select-String -Path $files.FullName -Pattern $pattern
    if ($hits) {
        Write-Warning "Privacy check flagged potential personal paths/secrets (matched content omitted for safety):"
        $rootPrefix = $RootDir.TrimEnd('\', '/') + '\'
        $hits | ForEach-Object {
            $rel = if ($_.Path.StartsWith($rootPrefix, [System.StringComparison]::OrdinalIgnoreCase)) { $_.Path.Substring($rootPrefix.Length) } else { $_.Filename }
            Write-Warning "  $($rel):$($_.LineNumber)"
        }
        return $false
    }
    Write-Host "[privacy] Clean (no personal paths or tokens detected)." -ForegroundColor Green
    return $true
}

switch ($Action) {
    "install" {
        # B08 + R2-B04 preflight: resolve full physical paths and block ANY bidirectional containment, parent aliasing, or file overwrite!
        $localItem = Get-ItemNoFollow -Path $LocalSkill
        $agentItem = Get-ItemNoFollow -Path $AgentsSkill
        $realLocal = Resolve-FullPhysicalPath -Path $LocalSkill
        $realAgents = Resolve-FullPhysicalPath -Path $AgentsSkill
        $realLocalParent = Resolve-FullPhysicalPath -Path (Split-Path -Parent $LocalSkill)
        $realAgentsParent = Resolve-FullPhysicalPath -Path (Split-Path -Parent $AgentsSkill)
        if ($realLocalParent -ieq $realAgentsParent) {
            throw "[safety] Refusing install: LocalSkill parent and AgentsSkill parent resolve to the same physical directory ($realLocalParent)."
        }
        $agentsAlreadyLinkedToLocal = ($null -ne $agentItem -and $agentItem.LinkType -and (Test-Path -LiteralPath $AgentsSkill -PathType Container) -and ($realAgents -ieq $realLocal))
        if (-not $agentsAlreadyLinkedToLocal) {
            if (Test-PathOverlap -PathA $realLocal -PathB $realAgents) {
                throw "[safety] Refusing install: LocalSkill ($realLocal) and AgentsSkill ($realAgents) overlap or form a nested/reverse link."
            }
            if ($null -ne $localItem -and $localItem.LinkType) {
                throw "[safety] Refusing install: $LocalSkill is a $($localItem.LinkType) (-> $realLocal); install requires a real directory at LocalSkill."
            }
        }
        if ($null -ne $agentItem -and (-not $agentItem.LinkType) -and (-not $agentItem.PSIsContainer)) {
            throw "[safety] Refusing install: $AgentsSkill is a regular file, not a directory or link; refusing to replace."
        }

        Assert-SafeRegularFilePath -FilePath $RepoRule -Label "repo rule"
        Assert-SafeRegularFilePath -FilePath $LocalRule -Label "local rule"

        $bakDir = New-UniqueBackupDir -Prefix "multi-model-mode-sync"
        if ((Test-Path -LiteralPath $LocalSkill) -or (Test-Path -LiteralPath $LocalRule)) {
            New-Item -ItemType Directory -Force -Path $bakDir | Out-Null
            if (Test-Path -LiteralPath $LocalSkill) {
                Copy-TreeClean -Src $LocalSkill -Dst (Join-Path $bakDir "skills\multi-model-mode")
            }
            if (Test-Path -LiteralPath $LocalRule) {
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

        $realLocalPost = Resolve-FullPhysicalPath -Path $LocalSkill
        $agentItem = Get-ItemNoFollow -Path $AgentsSkill
        if ($null -ne $agentItem) {
            if ($agentItem.LinkType) {
                $normTarget = Resolve-FullPhysicalPath -Path $AgentsSkill
                if ((Test-Path -LiteralPath $AgentsSkill -PathType Container) -and ($normTarget -ieq $realLocalPost)) {
                    Write-Host "[link] $AgentsSkill already linked -> $LocalSkill ($($agentItem.LinkType))"
                } else {
                    Write-Warning "[link] $AgentsSkill is an existing $($agentItem.LinkType) (target=$($agentItem.Target -join ',')); left untouched for safety."
                }
            } else {
                $bakAgentsParent = Join-Path $bakDir "agents\skills"
                New-Item -ItemType Directory -Force -Path $bakAgentsParent | Out-Null
                $bakAgentsDst = Join-Path $bakAgentsParent "multi-model-mode"
                Move-Item -LiteralPath $AgentsSkill -Destination $bakAgentsDst
                Write-Host "[backup] Moved existing $AgentsSkill -> $bakAgentsDst"
                try {
                    New-Item -ItemType Junction -Path $AgentsSkill -Target $LocalSkill | Out-Null
                    $verified = (Test-Path -LiteralPath $LocalSkill -PathType Container) -and (Test-Path -LiteralPath $AgentsSkill -PathType Container) -and ((Resolve-FullPhysicalPath -Path $AgentsSkill) -ieq (Resolve-FullPhysicalPath -Path $LocalSkill))
                    if (-not $verified) {
                        throw "Post-link verification failed: $AgentsSkill does not resolve to $LocalSkill"
                    }
                    Write-Host "[link] Linked $AgentsSkill -> $LocalSkill (Junction, verified)"
                } catch {
                    Write-Warning "[rollback] Junction creation/verification failed at $AgentsSkill; restoring original directory from $bakAgentsDst"
                    $broken = Get-ItemNoFollow -Path $AgentsSkill
                    if ($null -ne $broken -and $broken.LinkType) {
                        [System.IO.Directory]::Delete($AgentsSkill, $false)
                    }
                    if (-not (Get-ItemNoFollow -Path $AgentsSkill)) {
                        Move-Item -LiteralPath $bakAgentsDst -Destination $AgentsSkill
                    }
                    throw
                }
            }
        } else {
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $AgentsSkill) | Out-Null
            New-Item -ItemType Junction -Path $AgentsSkill -Target $LocalSkill | Out-Null
            $verified = (Test-Path -LiteralPath $LocalSkill -PathType Container) -and (Test-Path -LiteralPath $AgentsSkill -PathType Container) -and ((Resolve-FullPhysicalPath -Path $AgentsSkill) -ieq (Resolve-FullPhysicalPath -Path $LocalSkill))
            if (-not $verified) {
                $brokenNew = Get-ItemNoFollow -Path $AgentsSkill
                if ($null -ne $brokenNew -and $brokenNew.LinkType) {
                    [System.IO.Directory]::Delete($AgentsSkill, $false)
                }
                throw "Post-link verification failed: $AgentsSkill does not resolve to $LocalSkill"
            }
            Write-Host "[link] Linked $AgentsSkill -> $LocalSkill (Junction, verified)"
        }

        if (-not $SkipHooks) {
            $mmmCmd = Join-Path $LocalSkill "scripts\mmm-block.cmd"
            if (Test-Path -LiteralPath $mmmCmd) {
                & $mmmCmd install-hooks
                if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
            }
        }
        Write-Host "[done] Installation complete." -ForegroundColor Green
    }
    "pull-local" {
        if (-not (Test-Path -LiteralPath $LocalSkill)) { throw "Local skill not found: $LocalSkill" }
        Assert-NoSymlinksInTree -RootDir $LocalSkill -Label "local skill"
        Assert-NoSymlinksInTree -RootDir $RepoSkill -Label "repo skill"
        Assert-SafeRegularFilePath -FilePath $LocalRule -Label "local rule"
        Assert-SafeRegularFilePath -FilePath $RepoRule -Label "repo rule"
        $repoBak = New-UniqueBackupDir -Prefix "multi-model-mode-repo-pull"
        New-Item -ItemType Directory -Force -Path $repoBak | Out-Null
        if (Test-Path -LiteralPath $RepoSkill) {
            Copy-TreeClean -Src $RepoSkill -Dst (Join-Path $repoBak "skills\multi-model-mode")
        }
        if (Test-Path -LiteralPath $RepoRule) {
            New-Item -ItemType Directory -Force -Path (Join-Path $repoBak "rules") | Out-Null
            Copy-Item -Path $RepoRule -Destination (Join-Path $repoBak "rules\machine-safety.md") -Force
        }
        Write-Host "[backup] Backed up existing repo files to $repoBak before pull-local"

        Copy-TreeClean -Src $LocalSkill -Dst $RepoSkill
        if (Test-Path -LiteralPath $LocalRule) {
            Copy-Item -Path $LocalRule -Destination $RepoRule -Force
        }
        Write-Host "[pull-local] Synced local skill & rule into repo."
        $ok = Invoke-PrivacyCheck -RootDir $RepoRoot
        git -C $RepoRoot status -s
        if (-not $ok) {
            Write-Warning "Privacy check failed! Review flagged lines above before git commit / push."
            exit 1
        }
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
        $agentInfo = "exists=False"
        $ai = Get-ItemNoFollow -Path $AgentsSkill
        if ($null -ne $ai) {
            $lt = if ($ai.LinkType) { "$($ai.LinkType) -> $($ai.Target -join ',')" } elseif ($ai.PSIsContainer) { "Directory (copy)" } else { "File" }
            $agentInfo = "exists=True, $lt"
        }
        Write-Host "Repo root:    $RepoRoot"
        Write-Host "Local skill:  $LocalSkill (exists=$(Test-Path -LiteralPath $LocalSkill))"
        Write-Host "Agents skill: $AgentsSkill ($agentInfo)"
        Write-Host "Local rule:   $LocalRule (exists=$(Test-Path -LiteralPath $LocalRule))"
        Write-Host ""
        Write-Host "Usage:"
        Write-Host "  .\sync.ps1 install     # Backup local config, install skill + rule + junction + Git hooks"
        Write-Host "  .\sync.ps1 pull-local  # Backup repo files, sync local edits back + privacy scan"
        Write-Host "  .\sync.ps1 test        # Run all regression tests (test_*.py)"
    }
}
