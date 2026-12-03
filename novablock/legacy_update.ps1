# Update the existing launch registrations during a guarded restart.
param([string]$LiveSession, [switch]$Restore, [switch]$VerifyOriginal)

function Get-VerifiedRunRegistration {
    param([string]$Expected)
    $registryPath = 'HKLM:/Software/Microsoft/Windows/CurrentVersion/Run'
    $value = Get-ItemPropertyValue -LiteralPath $registryPath -Name 'NovaBlock'
    if (([string]$value).Trim(' ', '"') -ine $Expected) {
        throw 'Application startup registration has changed'
    }
    return [string]$value
}

function Get-VerifiedAppTasks {
    param($Folder, [string]$Expected)
    $specs = @(
        @{ Name='NovaBlockWatchdog'; Argument='--watchdog'; LogonType=5 },
        @{ Name='NovaBlockApp'; Argument=''; LogonType=3 }
    )
    $tasks = @()
    foreach ($spec in $specs) {
        $task = $Folder.GetTask($spec.Name)
        $definition = $task.Definition
        if (-not $task.Enabled -or $definition.Actions.Count -ne 1 -or
            [int]$definition.Principal.LogonType -ne $spec.LogonType) {
            throw 'Unexpected scheduled app task'
        }
        $action = $definition.Actions.Item(1)
        if ([int]$action.Type -ne 0 -or ([string]$action.Path).Trim('"') -ine $Expected -or
            ([string]$action.Arguments).Trim() -cne $spec.Argument -or
            -not [string]::IsNullOrWhiteSpace($action.WorkingDirectory)) {
            throw 'Task executable, arguments or working directory do not match'
        }
        $tasks += [pscustomobject]@{
            Name=$spec.Name
            Definition=$definition
            Descriptor=$task.GetSecurityDescriptor(7)
        }
    }
    return $tasks
}

function Set-PreservedTaskPath {
    param($Folder, $Task, [string]$Path)
    $definition = $Task.Definition
    $definition.Actions.Item(1).Path = $Path
    $principal = $definition.Principal
    # Update an existing task, retain its ACL, and suppress registration triggers.
    [void]$Folder.RegisterTaskDefinition($Task.Name, $definition, 52,
        $principal.UserId, $null, [int]$principal.LogonType, $Task.Descriptor)
}

function Get-VerifiedCommonShortcut {
    param([string]$Expected)
    $startup = [Environment]::GetFolderPath([Environment+SpecialFolder]::CommonStartup)
    $path = Join-Path $startup 'NovaBlock.lnk'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) { return $null }
    $item = Get-Item -LiteralPath $path
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        ($item.Directory.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw 'Unexpected startup shortcut object'
    }
    $shell = New-Object -ComObject 'WScript.Shell'
    $link = $shell.CreateShortcut($path)
    if ($link.TargetPath -ine $Expected -or -not [string]::IsNullOrWhiteSpace($link.Arguments)) {
        throw 'Unexpected startup shortcut target'
    }
    return $link
}

function Invoke-PreservedAppMigration {
    param($Folder, [string]$Previous, [string]$Replacement)
    $registryPath = 'HKLM:/Software/Microsoft/Windows/CurrentVersion/Run'
    $priorRegistration = Get-VerifiedRunRegistration $Previous
    $tasks = @(Get-VerifiedAppTasks $Folder $Previous)
    $shortcut = Get-VerifiedCommonShortcut $Previous
    $migrated = @()
    $shortcutChanged = $false
    if ($shortcut) { $priorWorkingDirectory = $shortcut.WorkingDirectory }
    $registrationChanged = $false
    try {
        foreach ($task in $tasks) {
            $migrated += $task
            Set-PreservedTaskPath $Folder $task $Replacement
        }
        if ($null -ne $shortcut) {
            $shortcutChanged = $true
            $shortcut.TargetPath = $Replacement
            $shortcut.WorkingDirectory = [IO.Path]::GetDirectoryName($Replacement)
            $shortcut.Save()
        }
        $registrationChanged = $true
        Set-ItemProperty -LiteralPath $registryPath -Name 'NovaBlock' -Value ('"' + $Replacement + '"')
        [void](Get-VerifiedRunRegistration $Replacement)
        $readback = @(Get-VerifiedAppTasks $Folder $Replacement)
        if ($readback.Count -ne $tasks.Count) { throw 'Unexpected scheduled app task count' }
        for ($index = 0; $index -lt $tasks.Count; $index++) {
            if ($readback[$index].Descriptor -cne $tasks[$index].Descriptor) {
                throw 'Scheduled app task security did not survive update'
            }
        }
        [void](Get-VerifiedCommonShortcut $Replacement)
    } catch {
        if ($registrationChanged) {
            Set-ItemProperty -LiteralPath $registryPath -Name 'NovaBlock' -Value $priorRegistration -ErrorAction Continue
        }
        if ($shortcutChanged) {
            try {
                $shortcut.TargetPath = $Previous
                $shortcut.WorkingDirectory = $priorWorkingDirectory
                $shortcut.Save()
            } catch {}
        }
        foreach ($task in $migrated) {
            try { Set-PreservedTaskPath $Folder $task $Previous } catch {}
        }
        throw
    }
}


function Test-TrustedApplicationObject {
    param([string]$Path, [switch]$Directory)
    $item = Get-Item -LiteralPath $Path
    if (($item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        $item.PSIsContainer -ne $Directory.IsPresent) { return $false }
    $acl = Get-Acl -LiteralPath $Path
    $trusted = @('S-1-5-18','S-1-5-32-544')
    $owner = ([Security.Principal.NTAccount]$acl.Owner).Translate([Security.Principal.SecurityIdentifier]).Value
    $writers = @($acl.Access | Where-Object {
        $_.AccessControlType -eq 'Allow' -and ([long]$_.FileSystemRights -band 0xD0156) -and
        $_.IdentityReference.Translate([Security.Principal.SecurityIdentifier]).Value -notin $trusted
    })
    return ($owner -in $trusted -and -not $writers.Count -and (-not $Directory -or $acl.AreAccessRulesProtected))
}

function Get-VerifiedMigrationDescriptor($Task) {
    $descriptor = $Task.GetSecurityDescriptor(7)
    $security = [Security.AccessControl.RawSecurityDescriptor]::new($descriptor)
    $permitted = @('S-1-5-18','S-1-5-32-544')
    if ($security.Owner.Value -notin $permitted -or
        $security.DiscretionaryAcl.Count -ne 2 -or
        @($security.DiscretionaryAcl | Where-Object { $_.SecurityIdentifier.Value -notin $permitted }).Count) {
        throw 'Scheduled update permissions were not verified'
    }
    return $descriptor
}

if ($LiveSession) {
    $ErrorActionPreference = 'Stop'
    try {
        $id = [Security.Principal.WindowsIdentity]::GetCurrent()
        if ($LiveSession -cnotmatch '^[a-f0-9]{32}$' -or
            -not [Security.Principal.WindowsPrincipal]::new($id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) { exit 21 }
        $data = Join-Path ([Environment]::GetFolderPath([Environment+SpecialFolder]::CommonApplicationData)) 'NovaBlock'
        $session = Join-Path $data ("update-session-" + $LiveSession)
        $candidate = Join-Path $data 'NovaBlock.exe'
        if (-not (Test-TrustedApplicationObject $data -Directory) -or
            -not (Test-TrustedApplicationObject $session -Directory) -or
            -not (Test-TrustedApplicationObject $candidate)) { exit 22 }
        $heartbeatFile = Join-Path $session 'guard-ready.json'
        $age = ([DateTime]::UtcNow - (Get-Item -LiteralPath $heartbeatFile).LastWriteTimeUtc).TotalSeconds
        $guard = Get-Content -LiteralPath $heartbeatFile -Raw | ConvertFrom-Json
        if ($age -lt 0 -or $age -gt 2 -or $guard.state -cne 'stop') { exit 23 }
        $plan = Get-Content -LiteralPath (Join-Path $session 'plan.json') -Raw | ConvertFrom-Json
        if ($plan.candidate -ine $candidate -or
            (Get-FileHash -LiteralPath $candidate -Algorithm SHA256).Hash -ine $plan.new_digest -or
            (Get-FileHash -LiteralPath $plan.previous -Algorithm SHA256).Hash -ine $plan.old_digest) { exit 24 }
        $svc = New-Object -ComObject 'Schedule.Service'
        $svc.Connect()
        if ($VerifyOriginal) {
            [void](Get-VerifiedRunRegistration $plan.previous)
            [void](Get-VerifiedAppTasks ($svc.GetFolder('\')) $plan.previous)
            [void](Get-VerifiedCommonShortcut $plan.previous)
        } elseif ($Restore) {
            Invoke-PreservedAppMigration ($svc.GetFolder('\')) $candidate $plan.previous
        } else {
            Invoke-PreservedAppMigration ($svc.GetFolder('\')) $plan.previous $candidate
        }
        exit 0
    } catch { exit 29 }
}

exit 31
