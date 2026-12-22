<#
  ARS v5 - setup for one branch folder (D:\ARS_PROJECT\<branch>).
  START_SERVERS.cmd calls this file; it can also be run on its own.

    -Mode Preflight   before DEV / PROD: install only what is missing or out of date.
                      Prints one line when everything is ready.
    -Mode Setup       menu 6 / "setup": check everything, install what is needed,
                      then test-load the backend code.
    -Mode Relock      "relock": install packages newly added to requirements.txt
                      and rewrite backend\requirements.lock from backend\venv.
    -Clean            with Setup: delete backend\venv and frontend\node_modules
                      first and rebuild both from scratch.

  What it looks after:
    - required software: Python 3.13 and Node.js 18+; the SQL Server ODBC driver,
      bcp and curl are checked too, with a warning only
    - backend\venv: created when missing; rebuilt when broken or copied from
      another folder (a copied venv still points at its old folder)
    - Python packages: exact versions from backend\requirements.lock
    - frontend packages: npm ci from frontend\package-lock.json
    - backend\.env must exist (it holds the database settings)

  A small stamp file (backend\venv\.ars-setup.json, frontend\node_modules\.ars-setup.json)
  remembers what was installed, so packages are reinstalled only when
  requirements.lock, requirements.txt or package-lock.json change.
  Nothing is installed while this folder's servers are running: Windows locks
  files that are in use.

  Exit code 0 = ready to start, 1 = something needs attention (the reason is printed).
#>
param(
    [ValidateSet('Preflight', 'Setup', 'Relock')]
    [string]$Mode = 'Preflight',
    [switch]$Clean
)

$ErrorActionPreference = 'Continue'

# ---- what this app needs ------------------------------------------------------
$PythonVersion = '3.13'                           # every venv is built with this major.minor
$NodeMinMajor  = 18                               # Vite 5 needs Node.js 18 or newer
$DefaultDriver = 'ODBC Driver 18 for SQL Server'  # config.py DB_DRIVER default
$BcpCandidates = @(                               # where get_data_bulk.py looks, after the bundled copy and PATH
    'C:\Program Files\Microsoft SQL Server\Client SDK\ODBC\180\Tools\Binn\bcp.exe',
    'C:\Program Files\Microsoft SQL Server\Client SDK\ODBC\170\Tools\Binn\bcp.exe'
)

# ---- paths ----------------------------------------------------------------------
$Root      = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path.TrimEnd('\') + '\'
$Folder    = Split-Path $Root.TrimEnd('\') -Leaf
$Backend   = Join-Path $Root 'backend'
$Frontend  = Join-Path $Root 'frontend'
$Venv      = Join-Path $Backend 'venv'
$VenvPy    = Join-Path $Venv 'Scripts\python.exe'
$LockFile  = Join-Path $Backend 'requirements.lock'
$ReqFile   = Join-Path $Backend 'requirements.txt'
$PkgLock   = Join-Path $Frontend 'package-lock.json'
$NodeMods  = Join-Path $Frontend 'node_modules'
$PyStamp   = Join-Path $Venv '.ars-setup.json'
$NodeStamp = Join-Path $NodeMods '.ars-setup.json'
$Loud      = $Mode -ne 'Preflight'   # Preflight prints only actions, warnings and errors

# ---- output -----------------------------------------------------------------------
function Say([string]$Tag, [string]$Msg) {
    $color = @{ 'OK' = 'Green'; '..' = 'Gray'; 'WARN' = 'Yellow'; 'ERROR' = 'Red' }[$Tag]
    Write-Host ('[{0}] {1}' -f $Tag, $Msg) -ForegroundColor $color
}
function Ok([string]$Msg) { if ($Loud) { Say 'OK' $Msg } }
function Info([string]$Msg) { Write-Host ('        ' + $Msg) }

# ---- helpers ----------------------------------------------------------------------
# Run a program and capture its output (for short checks; installs stream instead).
# $TimeoutMs: stop it after this long (-1 = wait for it to end).
function Invoke-Capture([string]$Exe, [string]$ArgLine, [string]$WorkDir = $Root, [int]$TimeoutMs = -1) {
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $Exe
    $psi.Arguments = $ArgLine
    $psi.WorkingDirectory = $WorkDir
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    try { $p = [System.Diagnostics.Process]::Start($psi) }
    catch { return [pscustomobject]@{ Code = -1; Out = ''; Err = $_.Exception.Message } }
    $out = $p.StandardOutput.ReadToEndAsync()
    $err = $p.StandardError.ReadToEndAsync()
    if (-not $p.WaitForExit($TimeoutMs)) {
        try { $p.Kill() } catch { }
        return [pscustomobject]@{ Code = -1; Out = ''; Err = "no answer in $TimeoutMs ms" }
    }
    [pscustomobject]@{ Code = $p.ExitCode; Out = $out.Result; Err = $err.Result }
}

function Get-PyVersion([string]$Exe) {
    $r = Invoke-Capture $Exe '-c "import sys; print(''%d.%d.%d'' % sys.version_info[:3])"'
    if ($r.Code -eq 0) { return $r.Out.Trim() }
    return $null
}

function MajorMinor([string]$Version) {
    if (-not $Version) { return '' }
    return (($Version -split '\.')[0..1]) -join '.'
}

function Get-Sha([string]$Path) {
    if (Test-Path -LiteralPath $Path) { return (Get-FileHash -Algorithm SHA256 -LiteralPath $Path).Hash }
    return ''
}

function Read-Stamp([string]$Path) {
    if (-not (Test-Path -LiteralPath $Path)) { return $null }
    try { return (Get-Content -Raw -LiteralPath $Path | ConvertFrom-Json) } catch { return $null }
}

function Write-Stamp([string]$Path, $Data) {
    if (-not (Test-Path -LiteralPath (Split-Path $Path -Parent))) { return }
    $o = [ordered]@{}
    foreach ($k in $Data.Keys) { $o[$k] = $Data[$k] }
    $o['at'] = Get-Date -Format 's'
    ($o | ConvertTo-Json -Compress) | Set-Content -LiteralPath $Path -Encoding ASCII
}

# Package names compare case-insensitively with - _ . treated alike (PEP 503).
function Norm([string]$Name) { return ($Name.Trim().ToLower() -replace '[-_.]+', '-') }

function Read-LockPins {
    $pins = @{}
    if (Test-Path -LiteralPath $LockFile) {
        foreach ($line in Get-Content -LiteralPath $LockFile) {
            if ($line -match '^\s*([A-Za-z0-9][A-Za-z0-9._-]*)(\[[^\]]*\])?==([^\s;#]+)') { $pins[(Norm $Matches[1])] = $Matches[3] }
        }
    }
    return $pins
}

function Get-InstalledPins {
    $pins = @{}
    $r = Invoke-Capture $VenvPy '-m pip freeze --disable-pip-version-check' $Backend
    if ($r.Code -ne 0) { return $null }
    foreach ($line in ($r.Out -split "`r?`n")) {
        if ($line -match '^\s*([A-Za-z0-9][A-Za-z0-9._-]*)==([^\s;#]+)') { $pins[(Norm $Matches[1])] = $Matches[2] }
    }
    return $pins
}

# Every package in requirements.lock installed at exactly its locked version?
function Test-LockSatisfied {
    $lock = Read-LockPins
    $have = Get-InstalledPins
    if (-not $lock.Count -or $null -eq $have) { return $false }
    foreach ($k in $lock.Keys) { if ($have[$k] -ne $lock[$k]) { return $false } }
    return $true
}

# Packages requirements.txt asks for that requirements.lock does not list.
function Get-ReqNotInLock {
    $lock = Read-LockPins
    $names = foreach ($line in Get-Content -LiteralPath $ReqFile) {
        if ($line -match '^\s*([A-Za-z0-9][A-Za-z0-9._-]*)') { Norm $Matches[1] }
    }
    return @($names | Where-Object { -not $lock.ContainsKey($_) } | Sort-Object -Unique)
}

function Get-EnvValue([string]$Name) {
    $f = Join-Path $Backend '.env'
    if (-not (Test-Path -LiteralPath $f)) { return $null }
    foreach ($line in Get-Content -LiteralPath $f) {
        if ($line -match ('^\s*' + [regex]::Escape($Name) + '\s*=\s*(.*)$')) { return $Matches[1].Trim().Trim('"').Trim("'") }
    }
    return $null
}

function Get-OdbcDrivers {
    $key = 'HKLM:\SOFTWARE\ODBC\ODBCINST.INI\ODBC Drivers'
    if (Test-Path $key) { return @((Get-Item $key).Property) }
    return @()
}

# Does this bcp know -Y (encryption) and -u (trust server certificate)? Same test as
# _bcp_takes_our_options() in get_data_bulk.py: started with no arguments, bcp prints
# its usage text. 30 s limit, so a bcp that can't start never holds up the launcher.
function Test-BcpOptions([string]$Path) {
    $r = Invoke-Capture $Path '' $Root 30000
    $usage = $r.Out + $r.Err
    return ($usage.Contains('-Y[') -and $usage.Contains('-u trust server certificate'))
}

# The bcp Get Data will use - same order as find_bcp() in get_data_bulk.py: the copy
# shipped in backend\tools\bcp (it only starts when ODBC Driver 18 is installed), then
# PATH, then the usual install folders. A bcp too old for our options is skipped.
function Find-Bcp([string[]]$Drivers) {
    $bundled = Join-Path $Backend 'tools\bcp\bcp.exe'
    $cands = @()
    if ((Test-Path -LiteralPath $bundled) -and $Drivers -contains $DefaultDriver) { $cands += $bundled }
    $onPath = Get-Command bcp.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($onPath) { $cands += $onPath.Source }
    $cands += @($BcpCandidates | Where-Object { Test-Path -LiteralPath $_ })
    $seen = @()
    foreach ($c in $cands) {
        if ($seen -contains $c) { continue }
        $seen += $c
        if (Test-BcpOptions $c) {
            if ($c -eq $bundled) { return "$c (bundled)" }
            return $c
        }
        Say 'WARN' "bcp too old (no -Y / -u), skipped: $c"
    }
    return $null
}

# This folder's server processes - same rule as START_SERVERS.cmd's STOP.
function Get-FolderServers {
    return @(Get-CimInstance Win32_Process | Where-Object {
        @('cmd.exe', 'python.exe', 'node.exe') -contains $_.Name -and $_.CommandLine -and
        $_.CommandLine.IndexOf($Root, [StringComparison]::OrdinalIgnoreCase) -ge 0 -and
        $_.CommandLine -match 'uvicorn\s+main:app|vite|run dev'
    })
}

# Move a folder aside first (all or nothing: a folder with files in use can't be
# renamed), then delete the moved copy - so a failure never leaves it half-deleted.
function Remove-FolderSafely([string]$Path, [string]$Label) {
    if (-not (Test-Path -LiteralPath $Path)) { return $true }
    $aside = "$Path.delete-me"
    if (Test-Path -LiteralPath $aside) { & cmd.exe /d /c rd /s /q "$aside" }
    try { Rename-Item -LiteralPath $Path -NewName (Split-Path $aside -Leaf) -ErrorAction Stop }
    catch {
        Say 'ERROR' "Could not remove $Label - a program is using it. Nothing was changed."
        Info 'Close any window or program using this folder, then try again.'
        return $false
    }
    & cmd.exe /d /c rd /s /q "$aside"
    if (Test-Path -LiteralPath $aside) { Say 'WARN' "The old $Label could not be fully deleted - delete $aside later." }
    return $true
}

function Test-CanInstall([string]$What) {
    # @() keeps a single process a list: Windows PowerShell 5.1 gives one object no .Count
    $p = @(Get-FolderServers)
    if (-not $p.Count) { return $true }
    Say 'ERROR' ("Can't {0} while this folder's servers are running ({1} processes) - Windows locks files in use." -f $What, $p.Count)
    Info 'Stop them first (START_SERVERS.cmd, option 4 STOP), then try again.'
    return $false
}

function Find-BasePython {
    $cands = New-Object System.Collections.Generic.List[string]
    $py = Get-Command py.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($py) {
        $r = Invoke-Capture $py.Source ('-{0} -c "import sys; print(sys.executable)"' -f $PythonVersion)
        if ($r.Code -eq 0) { $cands.Add($r.Out.Trim()) }
    }
    $cfg = Join-Path $Venv 'pyvenv.cfg'
    if (Test-Path -LiteralPath $cfg) {
        $home_ = Get-Content -LiteralPath $cfg | Where-Object { $_ -match '^\s*home\s*=' } | Select-Object -First 1
        if ($home_) { $cands.Add((Join-Path ($home_ -replace '^\s*home\s*=\s*', '').Trim() 'python.exe')) }
    }
    $digits = $PythonVersion -replace '\.', ''
    $cands.Add((Join-Path $env:LOCALAPPDATA "Programs\Python\Python$digits\python.exe"))
    $cands.Add("C:\Program Files\Python$digits\python.exe")
    foreach ($c in @(Get-Command python.exe -All -ErrorAction SilentlyContinue)) { $cands.Add($c.Source) }
    foreach ($c in $cands) {
        if ($c -and $c -notmatch '\\WindowsApps\\' -and (Test-Path -LiteralPath $c)) {
            if ((MajorMinor (Get-PyVersion $c)) -eq $PythonVersion) { return $c }
        }
    }
    return $null
}

# 'ok', 'missing', or the reason backend\venv must be rebuilt.
function Test-Venv {
    if (-not (Test-Path -LiteralPath $VenvPy)) { return 'missing' }
    $cfg = Join-Path $Venv 'pyvenv.cfg'
    if (-not (Test-Path -LiteralPath $cfg)) { return 'its pyvenv.cfg file is missing' }
    $kv = @{}
    foreach ($line in Get-Content -LiteralPath $cfg) { if ($line -match '^\s*([^=]+?)\s*=\s*(.*)$') { $kv[$Matches[1]] = $Matches[2].Trim() } }
    if ($kv['home'] -and -not (Test-Path -LiteralPath (Join-Path $kv['home'] 'python.exe'))) {
        return "the Python it was built from ($($kv['home'])) is no longer installed"
    }
    if ($kv['command'] -and $kv['command'] -match '-m venv\s+(.+)$') {
        $madeFor = ($Matches[1] -replace '^(--?\S+\s+)*', '').Trim().Trim('"').TrimEnd('\')
        if (-not [string]::Equals($madeFor, $Venv.TrimEnd('\'), [StringComparison]::OrdinalIgnoreCase)) {
            return "it was copied from $madeFor (a copied venv still points at its old folder)"
        }
    }
    $v = Get-PyVersion $VenvPy
    if (-not $v) { return 'its python.exe does not run' }
    if ((MajorMinor $v) -ne $PythonVersion) { return "it uses Python $v instead of $PythonVersion" }
    return 'ok'
}

# ---- steps ---------------------------------------------------------------------------
function Step-Prereqs {
    $ok = $true

    $script:BasePy = Find-BasePython
    if ($script:BasePy) { Ok "Python $PythonVersion : $script:BasePy" }
    else {
        Say 'ERROR' "Python $PythonVersion is not installed."
        Info "Install it:  winget install -e --id Python.Python.$PythonVersion   (or https://www.python.org/downloads/)"
        $ok = $false
    }

    $script:NodeMajor = 0
    $node = Get-Command node.exe -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $node) {
        Say 'ERROR' 'Node.js is not installed.'
        Info 'Install it:  winget install -e --id OpenJS.NodeJS.LTS   (or https://nodejs.org)'
        $ok = $false
    } else {
        $v = (Invoke-Capture $node.Source '--version').Out.Trim()
        $major = 0
        [void][int]::TryParse(($v.TrimStart('v') -split '\.')[0], [ref]$major)
        if ($major -lt $NodeMinMajor) {
            Say 'ERROR' "Node.js $v is too old - version $NodeMinMajor or newer is needed."
            Info 'Update it:  winget upgrade -e --id OpenJS.NodeJS.LTS'
            $ok = $false
        } elseif (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue)) {
            Say 'ERROR' 'npm was not found next to Node.js - reinstall Node.js.'
            $ok = $false
        } else {
            $script:NodeMajor = $major
            Ok "Node.js $v"
        }
    }

    # Warning only: the database settings can also name the driver outside .env.
    $drivers = Get-OdbcDrivers
    $driver = Get-EnvValue 'DB_DRIVER'
    if (-not $driver) { $driver = $DefaultDriver }
    if ($drivers -contains $driver) { Ok "Database driver: $driver" }
    else {
        Say 'WARN' "$driver is not installed - the backend connects to SQL Server with it."
        Info 'Install it (needs admin):  winget install --id Microsoft.msodbcsql.18 -e'
        Info 'or download: https://learn.microsoft.com/sql/connect/odbc/download-odbc-driver-for-sql-server'
    }

    $bcp = Find-Bcp $drivers
    if ($bcp) { Ok "bcp (fast Get Data loading): $bcp" }
    else {
        Say 'WARN' 'No bcp that Get Data can use - it still works, but loads about 8x slower.'
        Info 'Install "Microsoft Command Line Utilities for SQL Server" to get it.'
    }

    if (-not (Get-Command curl.exe -ErrorAction SilentlyContinue)) {
        Say 'WARN' 'curl.exe was not found - the launcher cannot tell when the backend is up.'
    }
    return $ok
}

function Step-EnvFile {
    if (Test-Path -LiteralPath (Join-Path $Backend '.env')) { Ok 'backend\.env (database settings) is present'; return $true }
    Say 'ERROR' 'backend\.env is missing - it holds the database settings the backend needs.'
    $mainEnv = Join-Path (Split-Path $Root.TrimEnd('\') -Parent) 'main\backend\.env'
    if ((Test-Path -LiteralPath $mainEnv) -and -not $mainEnv.StartsWith($Root, [StringComparison]::OrdinalIgnoreCase)) {
        Info "Copy it from the main folder:  copy `"$mainEnv`" `"$Backend\.env`""
    } else {
        Info 'Copy backend\.env.example to backend\.env and fill in the database settings.'
    }
    return $false
}

function Step-Venv {
    $state = Test-Venv
    if ($state -eq 'ok') { Ok "Python environment: backend\venv (Python $(Get-PyVersion $VenvPy))"; return 'ok' }
    if (-not $script:BasePy) { return 'failed' }    # already reported by Step-Prereqs
    if ($state -ne 'missing') {
        Say 'WARN' "backend\venv is broken: $state."
        if (-not (Test-CanInstall 'rebuild backend\venv')) { return 'failed' }
        Say '..' 'Removing the broken backend\venv ...'
        if (-not (Remove-FolderSafely $Venv 'backend\venv')) { return 'failed' }
    }
    Say '..' "Creating backend\venv with Python $PythonVersion ..."
    & $script:BasePy -m venv $Venv
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $VenvPy)) {
        Say 'ERROR' 'Could not create backend\venv - see the messages above.'
        return 'failed'
    }
    Say 'OK' 'Created backend\venv'
    return 'created'
}

function Step-PythonPackages {
    if (-not (Test-Path -LiteralPath $LockFile)) {
        Say 'ERROR' 'backend\requirements.lock is missing - it lists the exact Python package versions.'
        Info 'Create it in a folder where the app works:  START_SERVERS.cmd relock'
        return 'failed'
    }
    $want = [ordered]@{ lock = Get-Sha $LockFile; req = Get-Sha $ReqFile; python = MajorMinor (Get-PyVersion $VenvPy) }
    $have = Read-Stamp $PyStamp
    if ($have -and $have.lock -eq $want.lock -and $have.req -eq $want.req -and $have.python -eq $want.python) {
        Ok 'Python packages: up to date'
        return 'ok'
    }
    # Lock or requirements changed, or no stamp yet: install only if something differs.
    $notInLock = @(Get-ReqNotInLock)
    if (-not $notInLock.Count -and (Test-LockSatisfied)) {
        Write-Stamp $PyStamp $want
        Ok 'Python packages: match backend\requirements.lock'
        return 'ok'
    }
    if (-not (Test-CanInstall 'update Python packages')) { return 'failed' }
    Say '..' 'Installing Python packages from backend\requirements.lock (first time: 1-2 minutes) ...'
    & $VenvPy -m pip install --disable-pip-version-check --no-input -q -r $LockFile
    if ($LASTEXITCODE -ne 0) {
        Say 'ERROR' 'pip could not install backend\requirements.lock - see the messages above.'
        return 'failed'
    }
    if ($notInLock.Count) {
        Say 'WARN' ('requirements.txt has packages that requirements.lock does not: {0}' -f ($notInLock -join ', '))
        Say '..' 'Installing them from requirements.txt ...'
        & $VenvPy -m pip install --disable-pip-version-check --no-input -q -r $ReqFile
        if ($LASTEXITCODE -ne 0) {
            Say 'ERROR' 'pip could not install requirements.txt - see the messages above.'
            return 'failed'
        }
        Info 'Then run "START_SERVERS.cmd relock" and commit backend\requirements.lock,'
        Info 'so every folder and PC gets the same versions.'
    }
    $check = Invoke-Capture $VenvPy '-m pip check --disable-pip-version-check' $Backend
    if ($check.Code -ne 0) {
        Say 'WARN' 'pip check found package conflicts:'
        ($check.Out.Trim() -split "`r?`n") | Select-Object -First 10 | ForEach-Object { Info $_ }
    }
    Write-Stamp $PyStamp $want
    Say 'OK' 'Python packages installed'
    return 'installed'
}

function Step-NodePackages {
    if (-not $script:NodeMajor) { return 'failed' }    # already reported by Step-Prereqs
    if (-not (Test-Path -LiteralPath $PkgLock)) {
        Say 'ERROR' 'frontend\package-lock.json is missing - it lists the exact frontend package versions.'
        return 'failed'
    }
    $want = [ordered]@{ lock = Get-Sha $PkgLock; node = [string]$script:NodeMajor }
    $have = Read-Stamp $NodeStamp
    if ($have -and $have.lock -eq $want.lock -and $have.node -eq $want.node) {
        Ok 'Frontend packages: up to date'
        return 'ok'
    }
    if (-not $have -and (Test-Path -LiteralPath $NodeMods)) {
        # Installed before this script existed: keep it if npm says it is complete.
        $ls = Invoke-Capture 'cmd.exe' '/d /c npm ls --depth=0 --silent' $Frontend
        if ($ls.Code -eq 0) {
            Write-Stamp $NodeStamp $want
            Ok 'Frontend packages: match frontend\package-lock.json'
            return 'ok'
        }
    }
    if (-not (Test-CanInstall 'update frontend packages')) { return 'failed' }
    Say '..' 'Installing frontend packages with npm ci (about 1 minute) ...'
    Push-Location -LiteralPath $Frontend
    & npm.cmd ci --no-audit --no-fund --loglevel=error
    $rc = $LASTEXITCODE
    Pop-Location
    if ($rc -ne 0) {
        Say 'ERROR' 'npm ci failed - see the messages above.'
        return 'failed'
    }
    Write-Stamp $NodeStamp $want
    Say 'OK' 'Frontend packages installed'
    return 'installed'
}

# Import the backend without starting it: a missing package shows up here,
# before any server window opens. Does not touch the database.
function Step-LoadTest {
    Say '..' 'Test-loading the backend code ...'
    $r = Invoke-Capture $VenvPy '-W ignore -c "import os, sys; sys.path.insert(0, os.getcwd()); import main; print(len(main.app.routes))"' $Backend
    if ($r.Code -eq 0) { Say 'OK' 'Backend code loads'; return $true }
    Say 'ERROR' 'The backend code does not load:'
    ($r.Err.Trim() -split "`r?`n") | Select-Object -Last 12 | ForEach-Object { Info $_ }
    return $false
}

function Invoke-Relock {
    $state = Test-Venv
    if ($state -ne 'ok') {
        Say 'ERROR' 'backend\venv is missing or broken - run SETUP (option 6) first.'
        return $false
    }
    if (-not (Test-CanInstall 'change Python packages')) { return $false }
    $old = Read-LockPins
    Say '..' 'Installing anything requirements.txt needs that is not installed yet ...'
    & $VenvPy -m pip install --disable-pip-version-check --no-input -q -r $ReqFile
    if ($LASTEXITCODE -ne 0) {
        Say 'ERROR' 'pip could not install requirements.txt - see the messages above.'
        return $false
    }
    $r = Invoke-Capture $VenvPy '-m pip freeze --disable-pip-version-check' $Backend
    $pins = @(($r.Out -split "`r?`n") | ForEach-Object { $_.Trim() } |
              Where-Object { $_ -match '^[A-Za-z0-9][A-Za-z0-9._-]*(\[[^\]]*\])?==' })
    if ($r.Code -ne 0 -or -not $pins.Count) {
        Say 'ERROR' 'pip freeze did not return the installed packages.'
        return $false
    }
    $header = @(
        '# Exact Python package versions for local setup (START_SERVERS.cmd / tools\launcher\setup.ps1).',
        '# Every branch folder and PC installs exactly these into backend\venv.',
        '# requirements.txt stays the list of what the app needs (minimum versions).',
        '# After adding a package to requirements.txt, run:  START_SERVERS.cmd relock',
        ('# Generated with Python {0} on {1}.' -f (Get-PyVersion $VenvPy), (Get-Date -Format 'yyyy-MM-dd'))
    )
    [IO.File]::WriteAllLines($LockFile, [string[]]($header + $pins), (New-Object Text.UTF8Encoding($false)))
    $new = Read-LockPins
    $added   = @($new.Keys | Where-Object { -not $old.ContainsKey($_) } | Sort-Object)
    $removed = @($old.Keys | Where-Object { -not $new.ContainsKey($_) } | Sort-Object)
    $changed = @($new.Keys | Where-Object { $old.ContainsKey($_) -and $old[$_] -ne $new[$_] } | Sort-Object)
    foreach ($k in $added)   { Info "+ $k $($new[$k])" }
    foreach ($k in $removed) { Info "- $k $($old[$k])" }
    foreach ($k in $changed) { Info "~ $k $($old[$k]) -> $($new[$k])" }
    Write-Stamp $PyStamp ([ordered]@{ lock = Get-Sha $LockFile; req = Get-Sha $ReqFile; python = MajorMinor (Get-PyVersion $VenvPy) })
    if (-not ($added.Count + $removed.Count + $changed.Count)) { Say 'OK' "backend\requirements.lock written - $($pins.Count) packages, no version changes." }
    else { Say 'OK' "backend\requirements.lock written - $($pins.Count) packages. Commit it so every folder gets these versions." }
    return $true
}

# ---- main ------------------------------------------------------------------------------
if ($Loud) {
    Write-Host ''
    Write-Host "  ARS v5 [$Folder] - $Mode   ($Root)"
    Write-Host ''
}

if ($Mode -eq 'Relock') {
    if (Invoke-Relock) { exit 0 } else { exit 1 }
}

$failed  = $false
$changed = $false

if (-not (Step-Prereqs)) { $failed = $true }
if (-not (Step-EnvFile)) { $failed = $true }

if ($Clean) {
    if (-not (Test-CanInstall 'rebuild backend\venv and frontend\node_modules')) { exit 1 }
    Say '..' 'Removing backend\venv and frontend\node_modules for a clean rebuild ...'
    if (-not (Remove-FolderSafely $Venv 'backend\venv')) { exit 1 }
    if (-not (Remove-FolderSafely $NodeMods 'frontend\node_modules')) { exit 1 }
}

$venvState = Step-Venv
if ($venvState -eq 'failed') { $failed = $true }
else {
    if ($venvState -eq 'created') { $changed = $true }
    $pyState = Step-PythonPackages
    if ($pyState -eq 'failed') { $failed = $true } elseif ($pyState -eq 'installed') { $changed = $true }
}

$nodeState = Step-NodePackages
if ($nodeState -eq 'failed') { $failed = $true } elseif ($nodeState -eq 'installed') { $changed = $true }

if (-not $failed -and ($Loud -or $changed)) {
    if (-not (Step-LoadTest)) { $failed = $true }
}

if ($failed) {
    Write-Host ''
    Say 'ERROR' 'Setup is not complete - fix the item(s) above, then run SETUP (option 6) or start again.'
    exit 1
}
if ($Loud) {
    Write-Host ''
    Say 'OK' 'Everything this folder needs is installed - ready for DEV / PROD.'
} else {
    Say 'OK' 'Setup check passed'
}
exit 0
