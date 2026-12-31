param(
    [Parameter(Position = 0)]
    [ValidateSet("install", "pull-local", "test", "status")]
    [string]$Action = "status",

    [switch]$LinkAgentsSkill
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
    $cur = $full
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

function Assert-NoLegacyArchivedEntries {
    param([string]$SkillDir, [string]$Label)
    $legacy = @(
        "scripts\mmm-block",
        "scripts\mmm-block.cmd",
        "scripts\mmm_v2.py",
        "scripts\mmm_quota.py",
        "scripts\mmm_orca.py",
        "scripts\mmm_retire.py",
        "scripts\mmm_live_view.py",
        "scripts\pi_ro_guard.ts",
        "scripts\hooks",
        "config\models-policy.json",
        "templates\HANDOFF.template.md"
    )
    $hits = @()
    foreach ($rel in $legacy) {
        if (Test-Path -LiteralPath (Join-Path $SkillDir $rel)) {
            $hits += $rel
        }
    }
    if ($hits.Count -gt 0) {
        throw "[safety] Refusing sync: $Label contains archived v4 legacy entries (run install first or clean local dir): $($hits -join ', ')"
    }
}

function Invoke-PrivacyCheck {
    param([string]$RootDir)
    $files = Get-ChildItem -Path $RootDir -Recurse -File | Where-Object {
        $_.FullName -notmatch '[\\/]\.git[\\/]' -and $_.FullName -notmatch '[\\/]bak[\\/]' -and $_.FullName -notmatch '__pycache__' -and $_.Name -notin @('sync.ps1', 'sync.sh')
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
        if (-not (Test-Path -LiteralPath $RepoSkill -PathType Container)) {
            throw "[safety] Refusing install: repo skill directory missing: $RepoSkill"
        }
        if (-not (Test-Path -LiteralPath (Join-Path $RepoSkill "SKILL.md") -PathType Leaf)) {
            throw "[safety] Refusing install: repo SKILL.md missing: $RepoSkill"
        }
        if (-not (Test-Path -LiteralPath $RepoRule -PathType Leaf)) {
            throw "[safety] Refusing install: repo rule file missing: $RepoRule"
        }
        Assert-NoSymlinksInTree -RootDir $RepoSkill -Label "repo skill"
        if (Test-Path -LiteralPath $LocalSkill) {
            Assert-NoSymlinksInTree -RootDir $LocalSkill -Label "local skill"
        }

        $bakDir = New-UniqueBackupDir -Prefix "multi-model-mode-sync"
        $movedLocalSkill = $false
        $backedLocalRule = $false
        $bakSkillPath = Join-Path $bakDir "skills\multi-model-mode"
        $bakRulePath = Join-Path $bakDir "rules\machine-safety.md"
        if ((Test-Path -LiteralPath $LocalSkill) -or (Test-Path -LiteralPath $LocalRule)) {
            New-Item -ItemType Directory -Force -Path $bakDir | Out-Null
            if (Test-Path -LiteralPath $LocalSkill) {
                New-Item -ItemType Directory -Force -Path (Join-Path $bakDir "skills") | Out-Null
                Move-Item -LiteralPath $LocalSkill -Destination $bakSkillPath
                $movedLocalSkill = $true
            }
            if (Test-Path -LiteralPath $LocalRule) {
                New-Item -ItemType Directory -Force -Path (Join-Path $bakDir "rules") | Out-Null
                Copy-Item -Path $LocalRule -Destination $bakRulePath -Force
                $backedLocalRule = $true
            }
            Write-Host "[backup] Backed up existing local files to $bakDir"
        }

        try {
            Copy-TreeClean -Src $RepoSkill -Dst $LocalSkill
            New-Item -ItemType Directory -Force -Path (Split-Path -Parent $LocalRule) | Out-Null
            Copy-Item -Path $RepoRule -Destination $LocalRule -Force
        } catch {
            Write-Warning "[rollback] Install copy failed ($($_.Exception.Message)); restoring original local files from $bakDir"
            if (Test-Path -LiteralPath $LocalSkill) {
                New-Item -ItemType Directory -Force -Path $bakDir | Out-Null
                Move-Item -LiteralPath $LocalSkill -Destination (Join-Path $bakDir "failed-partial")
            }
            if ($movedLocalSkill -and (Test-Path -LiteralPath $bakSkillPath)) {
                Move-Item -LiteralPath $bakSkillPath -Destination $LocalSkill
            }
            if ($backedLocalRule -and (Test-Path -LiteralPath $bakRulePath)) {
                Copy-Item -Path $bakRulePath -Destination $LocalRule -Force
            }
            throw
        }
        Write-Host "[install] Installed skill -> $LocalSkill"
        Write-Host "[install] Installed rule  -> $LocalRule"

        $realLocalPost = Resolve-FullPhysicalPath -Path $LocalSkill
        $agentItem = Get-ItemNoFollow -Path $AgentsSkill
        if (-not $LinkAgentsSkill) {
            # v4.0.0: Do NOT expose coordinator skill to ~/.agents/skills/ by default (prevents Codex worker self-pollution)
            if ($null -ne $agentItem) {
                if ($agentItem.LinkType) {
                    $normTarget = Resolve-FullPhysicalPath -Path $AgentsSkill
                    if ($normTarget -ieq $realLocalPost -or $normTarget -ieq (Resolve-FullPhysicalPath -Path (Join-Path $bakDir "skills\multi-model-mode"))) {
                        [System.IO.Directory]::Delete($AgentsSkill, $false)
                        Write-Host "[unlink] Detached $AgentsSkill junction (prevents Codex worker auto-loading coordinator skill; use -LinkAgentsSkill to opt in)"
                    } else {
                        Write-Warning "[link] $AgentsSkill is a $($agentItem.LinkType) pointing elsewhere ($($agentItem.Target -join ',')); left untouched."
                    }
                } else {
                    $bakAgentsParent = Join-Path $bakDir "agents\skills"
                    New-Item -ItemType Directory -Force -Path $bakAgentsParent | Out-Null
                    $bakAgentsDst = Join-Path $bakAgentsParent "multi-model-mode"
                    Move-Item -LiteralPath $AgentsSkill -Destination $bakAgentsDst
                    Write-Host "[backup] Moved $AgentsSkill -> $bakAgentsDst (prevents Codex worker auto-loading coordinator skill)"
                }
            }
        } else {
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
        }

        Write-Host "[done] Installation complete." -ForegroundColor Green
    }
    "pull-local" {
        if (-not (Test-Path -LiteralPath $LocalSkill -PathType Container)) { throw "Local skill directory not found: $LocalSkill" }
        if (-not (Test-Path -LiteralPath (Join-Path $LocalSkill "SKILL.md") -PathType Leaf)) { throw "Local SKILL.md not found: $LocalSkill" }
        Assert-NoSymlinksInTree -RootDir $LocalSkill -Label "local skill"
        Assert-NoSymlinksInTree -RootDir $RepoSkill -Label "repo skill"
        Assert-NoLegacyArchivedEntries -SkillDir $LocalSkill -Label "local skill"
        Assert-SafeRegularFilePath -FilePath $LocalRule -Label "local rule"
        Assert-SafeRegularFilePath -FilePath $RepoRule -Label "repo rule"
        $repoBak = New-UniqueBackupDir -Prefix "multi-model-mode-repo-pull"
        $movedRepoSkill = $false
        $backedRepoRule = $false
        $bakRepoSkill = Join-Path $repoBak "skills\multi-model-mode"
        $bakRepoRule = Join-Path $repoBak "rules\machine-safety.md"
        New-Item -ItemType Directory -Force -Path $repoBak | Out-Null
        if (Test-Path -LiteralPath $RepoSkill) {
            New-Item -ItemType Directory -Force -Path (Join-Path $repoBak "skills") | Out-Null
            Move-Item -LiteralPath $RepoSkill -Destination $bakRepoSkill
            $movedRepoSkill = $true
        }
        if (Test-Path -LiteralPath $RepoRule) {
            New-Item -ItemType Directory -Force -Path (Join-Path $repoBak "rules") | Out-Null
            Copy-Item -Path $RepoRule -Destination $bakRepoRule -Force
            $backedRepoRule = $true
        }
        Write-Host "[backup] Backed up existing repo files to $repoBak before pull-local"

        try {
            Copy-TreeClean -Src $LocalSkill -Dst $RepoSkill
            if (Test-Path -LiteralPath $LocalRule -PathType Leaf) {
                Copy-Item -Path $LocalRule -Destination $RepoRule -Force
            }
        } catch {
            Write-Warning "[rollback] pull-local copy failed ($($_.Exception.Message)); restoring original repo files from $repoBak"
            if (Test-Path -LiteralPath $RepoSkill) {
                Move-Item -LiteralPath $RepoSkill -Destination (Join-Path $repoBak "failed-partial")
            }
            if ($movedRepoSkill -and (Test-Path -LiteralPath $bakRepoSkill)) {
                Move-Item -LiteralPath $bakRepoSkill -Destination $RepoSkill
            }
            if ($backedRepoRule -and (Test-Path -LiteralPath $bakRepoRule)) {
                Copy-Item -Path $bakRepoRule -Destination $RepoRule -Force
            }
            throw
        }
        Write-Host "[pull-local] Cleanly synced local skill & rule into repo (archived files will not resurrect)."
        $ok = Invoke-PrivacyCheck -RootDir $RepoRoot
        git -C $RepoRoot status -s
        if (-not $ok) {
            Write-Warning "Privacy check failed! Review flagged lines above before git commit / push."
            exit 1
        }
    }
    "test" {
        $testsDir = Join-Path $RepoSkill "scripts\tests"
        $prevTestMode = $env:MMM_TEST_MODE
        $env:MMM_TEST_MODE = "1"
        $testExit = 1
        try {
            python -m unittest discover -s $testsDir -p "test_*.py" -v
            $testExit = $LASTEXITCODE
        } finally {
            if ($null -eq $prevTestMode) {
                [Environment]::SetEnvironmentVariable("MMM_TEST_MODE", $null, "Process")
            } else {
                $env:MMM_TEST_MODE = $prevTestMode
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
        Write-Host "  .\sync.ps1 install     # Backup local config, install v5 skill + rule (no ~/.agents pollution)"
        Write-Host "  .\sync.ps1 pull-local  # Backup repo skill dir (move), cleanly sync local edits back + privacy scan"
        Write-Host "  .\sync.ps1 test        # Run all regression tests (test_*.py)"
    }
}
