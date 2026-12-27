# Exercise the installer as a black box; substitute publishing and protocol registration only.
$ErrorActionPreference = 'Stop'
if (-not $IsWindows -and $env:OS -ne 'Windows_NT') { Write-Output 'SKIP: Windows installer checks require Windows.'; return }
$originalInstaller = Join-Path (Split-Path $PSScriptRoot -Parent) 'install-windows.ps1'
$converterSource = Join-Path $PSScriptRoot '../../workers/freecad/converter'
$converterFiles = @(Get-ChildItem -LiteralPath $converterSource -Filter '*.py' -File | Where-Object {
    $_.Name -notlike '*_test.py'
})
$tempParent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
$testRoot = Join-Path $tempParent ('modelryx-installer-' + [guid]::NewGuid().ToString('N'))
$state = [pscustomobject]@{ Calls = [Collections.Generic.List[object]]::new(); RegistryCalls = 0 }

function dotnet {
    $arguments = @($args)
    $outputIndex = [Array]::IndexOf($arguments, '-o')
    if ($arguments[0] -ne 'publish' -or $outputIndex -lt 0) { throw 'Unexpected dotnet invocation.' }
    $output = $arguments[$outputIndex + 1]
    [IO.Directory]::CreateDirectory($output) | Out-Null
    $project = [IO.Path]::GetFileNameWithoutExtension($arguments[1])
    [IO.File]::WriteAllText((Join-Path $output ($project + '.exe')), 'test publish marker')
    $state.Calls.Add([pscustomobject]@{ Project = $project; Arguments = $arguments })
    $global:LASTEXITCODE = 0
}
function New-Item {
    param([string]$Path, [string]$ItemType, [switch]$Force)
    if ($Path -like 'HKCU:\*') { $state.RegistryCalls++; return }
    Microsoft.PowerShell.Management\New-Item -Path $Path -ItemType $ItemType -Force:$Force
}
function Set-Item {
    param([string]$Path, $Value)
    if ($Path -notlike 'HKCU:\*') { throw 'Unexpected Set-Item target.' }
    $state.RegistryCalls++
}
function New-ItemProperty {
    param([string]$Path, [string]$Name, $Value, [switch]$Force)
    if ($Path -notlike 'HKCU:\*') { throw 'Unexpected registry property target.' }
    $state.RegistryCalls++
}

try {
    foreach ($case in @('source', 'release')) {
        $state.Calls.Clear(); $state.RegistryCalls = 0
        $directory = Join-Path $testRoot $case
        $agentSource = Join-Path $directory 'source/local_cad_agent'
        [IO.Directory]::CreateDirectory($agentSource) | Out-Null
        [IO.File]::Copy($originalInstaller, (Join-Path $agentSource 'install-windows.ps1'))
        Copy-Item -LiteralPath (Join-Path (Split-Path $originalInstaller) 'register-preprocessor.ps1') -Destination $agentSource
        if ($case -eq 'source') {
            foreach ($relative in @(
                'preprocessor/modelryx_freecad_preprocessor.py',
                'shared/modelryx_freecad_shared.py',
                'converter/fcstd_to_modelryx_glb.py'
            )) {
                $fixture = Join-Path $directory "source/workers/freecad/$relative"
                [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($fixture)) | Out-Null
                [IO.File]::WriteAllText($fixture, 'fixture')
            }
            foreach ($source in $converterFiles) {
                Copy-Item -LiteralPath $source.FullName -Destination (Join-Path $directory "source/workers/freecad/converter/$($source.Name)") -Force
            }
        }
        if ($case -eq 'release') {
            $release = Join-Path $agentSource 'artifacts/win-x64'
            [IO.Directory]::CreateDirectory($release) | Out-Null
            [IO.File]::WriteAllText((Join-Path $release 'Modelryx.LocalCad.Agent.exe'), 'prebuilt marker')
            $prebuiltFreeCad = Join-Path $release 'preprocessors/freecad'
            [IO.Directory]::CreateDirectory($prebuiltFreeCad) | Out-Null
            foreach ($source in $converterFiles) {
                Copy-Item -LiteralPath $source.FullName -Destination $prebuiltFreeCad
            }
            [IO.File]::WriteAllText((Join-Path $prebuiltFreeCad 'modelryx_freecad_preprocessor.py'), 'preprocessor marker')
            [IO.File]::WriteAllText((Join-Path $prebuiltFreeCad 'modelryx_freecad_shared.py'), 'shared marker')
        }
        $install = Join-Path $directory 'install'
        & (Join-Path $agentSource 'install-windows.ps1') -InstallDirectory $install
        if (@(Get-ChildItem -LiteralPath (Join-Path $install 'app') -Recurse -Filter '*.py').Count) {
            throw 'The generic agent must not bundle native CAD Python files.'
        }
        $settings = Get-Content -LiteralPath (Join-Path $install 'app/settings.json') -Raw | ConvertFrom-Json
        if ($settings.PSObject.Properties.Name -match '^FreeCad') { throw 'Generic settings contain FreeCAD configuration.' }
        $expectedBuilds = if ($case -eq 'source') { 1 } else { 0 }
        if ($state.Calls.Count -ne $expectedBuilds) { throw "Unexpected publish count for $case" }
        if ($state.RegistryCalls -eq 0) { throw 'Protocol registration was not exercised.' }
        if ($case -eq 'source') {
            $settings.ExternalPreprocessors = @([pscustomobject]@{ Id = 'example'; Executable = 'example.exe' })
            $settings.AllowedOrigins = @('http://192.168.50.53:5173')
            $settings | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $install 'app/settings.json') -Encoding UTF8
            & (Join-Path $agentSource 'install-windows.ps1') -InstallDirectory $install
            $reinstalledSettings = Get-Content -LiteralPath (Join-Path $install 'app/settings.json') -Raw | ConvertFrom-Json
            if (@($reinstalledSettings.ExternalPreprocessors)[0].Id -ne 'example') { throw 'External registration was not preserved.' }
            if (@($reinstalledSettings.AllowedOrigins) -notcontains 'http://192.168.50.53:5173') {
                throw 'The installer did not preserve the configured web origin.'
            }
        }
        Write-Output "PASS: $case ($expectedBuilds publishes)"
    }

    # Windows locks the file of a running program, so the installer must stop and restart the agent.
    $directory = Join-Path $testRoot 'running'
    $agentSource = Join-Path $directory 'source'
    $release = Join-Path $agentSource 'artifacts/win-x64'
    $app = Join-Path $directory 'install/app'
    [IO.Directory]::CreateDirectory($release) | Out-Null
    [IO.Directory]::CreateDirectory($app) | Out-Null
    foreach ($name in 'install-windows.ps1', 'register-preprocessor.ps1') {
        Copy-Item -LiteralPath (Join-Path (Split-Path $originalInstaller) $name) -Destination $agentSource
    }
    $program = Join-Path $env:SystemRoot 'System32/ping.exe'
    $installed = Join-Path $app 'Modelryx.LocalCad.Agent.exe'
    Copy-Item -LiteralPath $program -Destination $installed
    Copy-Item -LiteralPath $program -Destination (Join-Path $release 'Modelryx.LocalCad.Agent.exe')
    $running = Start-Process -FilePath $installed -ArgumentList '-t', '127.0.0.1' -WindowStyle Hidden -PassThru
    try {
        Start-Sleep -Milliseconds 500
        if ($running.HasExited) { throw 'The stand-in for the agent did not keep running.' }
        $output = & (Join-Path $agentSource 'install-windows.ps1') -InstallDirectory (Join-Path $directory 'install') `
            -AllowedOrigins 'https://pdm.example.com' 6>&1 | Out-String
        if (-not $running.WaitForExit(5000)) { throw 'The running agent was not stopped.' }
        if ($output -notmatch 'Started the Local CAD Agent again') { throw 'The agent was not started again.' }
        $settings = Get-Content -LiteralPath (Join-Path $app 'settings.json') -Raw | ConvertFrom-Json
        if (@($settings.AllowedOrigins) -notcontains 'https://pdm.example.com') { throw 'The new address was not saved.' }
    }
    finally {
        if (-not $running.HasExited) { $running.Kill() }
        Get-Process -Name 'Modelryx.LocalCad.Agent' -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -eq $installed } | Stop-Process -Force
        Start-Sleep -Milliseconds 300
    }
    Write-Output 'PASS: running agent is replaced'
}
finally {
    $resolved = [IO.Path]::GetFullPath($testRoot)
    if (-not $resolved.StartsWith($tempParent + '\', [StringComparison]::OrdinalIgnoreCase) -or
        [IO.Path]::GetFileName($resolved) -notlike 'modelryx-installer-*') { throw 'Refusing cleanup outside the test-owned directory.' }
    if (Test-Path -LiteralPath $resolved) { Remove-Item -LiteralPath $resolved -Recurse -Force }
}
