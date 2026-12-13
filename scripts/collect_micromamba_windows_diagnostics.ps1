param(
    [Parameter(Mandatory = $true)]
    [string]$MicromambaPath,
    [string]$OutputPath = (Join-Path ([Environment]::GetFolderPath("Desktop")) "Kapp-micromamba-diagnostics.json")
)

$ErrorActionPreference = "Stop"

function Invoke-Safely {
    param([scriptblock]$Action)
    try { return & $Action } catch { return [pscustomobject]@{ error = $_.Exception.Message } }
}

function Get-CrashEvents {
    param([string]$LogName, [int[]]$Ids, [datetime]$StartTime)
    Invoke-Safely {
        @(Get-WinEvent -FilterHashtable @{ LogName = $LogName; Id = $Ids; StartTime = $StartTime } -ErrorAction Stop |
            Where-Object { $_.Message -match "micromamba" } |
            Select-Object TimeCreated, Id, ProviderName, LevelDisplayName, Message)
    }
}

function Invoke-MicromambaProbe {
    param([string]$Executable)
    $start = Get-Date
    $process = New-Object System.Diagnostics.Process
    $process.StartInfo = New-Object System.Diagnostics.ProcessStartInfo
    $process.StartInfo.FileName = $Executable
    $process.StartInfo.Arguments = "--version"
    $process.StartInfo.UseShellExecute = $false
    $process.StartInfo.CreateNoWindow = $true
    $process.StartInfo.RedirectStandardOutput = $true
    $process.StartInfo.RedirectStandardError = $true
    try {
        if (-not $process.Start()) { throw "Process did not start." }
        if (-not $process.WaitForExit(10000)) {
            $process.Kill()
            return [pscustomobject]@{ timedOut = $true; elapsedMs = [int]((Get-Date) - $start).TotalMilliseconds }
        }
        $signedExitCode = [int]$process.ExitCode
        $unsignedExitCode = [BitConverter]::ToUInt32([BitConverter]::GetBytes($signedExitCode), 0)
        return [pscustomobject]@{
            timedOut = $false
            exitCode = $unsignedExitCode
            exitCodeHex = ("0x{0:X8}" -f $unsignedExitCode)
            elapsedMs = [int]((Get-Date) - $start).TotalMilliseconds
            stdout = $process.StandardOutput.ReadToEnd()
            stderr = $process.StandardError.ReadToEnd()
        }
    } catch {
        return [pscustomobject]@{ startError = $_.Exception.Message }
    } finally {
        $process.Dispose()
    }
}

$resolvedPath = (Resolve-Path -LiteralPath $MicromambaPath).Path
$eventStart = (Get-Date).AddMinutes(-30)
$probe = Invoke-MicromambaProbe -Executable $resolvedPath
Start-Sleep -Seconds 2

$result = [ordered]@{
    generatedAt = (Get-Date).ToUniversalTime().ToString("o")
    micromamba = [ordered]@{
        path = $resolvedPath
        file = Invoke-Safely { Get-Item -LiteralPath $resolvedPath | Select-Object Length, CreationTimeUtc, LastWriteTimeUtc, VersionInfo }
        sha256 = Invoke-Safely { (Get-FileHash -LiteralPath $resolvedPath -Algorithm SHA256).Hash }
        signature = Invoke-Safely {
            $signature = Get-AuthenticodeSignature -LiteralPath $resolvedPath
            [pscustomobject]@{
                status = $signature.Status.ToString()
                statusMessage = $signature.StatusMessage
                signerSubject = $signature.SignerCertificate.Subject
                signerThumbprint = $signature.SignerCertificate.Thumbprint
            }
        }
        alternateStreams = Invoke-Safely { Get-Item -LiteralPath $resolvedPath -Stream * | Select-Object Stream, Length }
        probe = $probe
    }
    operatingSystem = Invoke-Safely { Get-CimInstance Win32_OperatingSystem | Select-Object Caption, Version, BuildNumber, OSArchitecture, LastBootUpTime }
    computer = Invoke-Safely { Get-CimInstance Win32_ComputerSystem | Select-Object Manufacturer, Model, SystemType, TotalPhysicalMemory, HypervisorPresent }
    processors = Invoke-Safely { @(Get-CimInstance Win32_Processor | Select-Object Name, Manufacturer, Architecture, AddressWidth, NumberOfCores, NumberOfLogicalProcessors, Revision) }
    bios = Invoke-Safely { Get-CimInstance Win32_BIOS | Select-Object Manufacturer, SMBIOSBIOSVersion, ReleaseDate }
    environment = [ordered]@{
        processorIdentifier = $env:PROCESSOR_IDENTIFIER
        processorArchitecture = $env:PROCESSOR_ARCHITECTURE
        userProfile = $env:USERPROFILE
        temp = $env:TEMP
    }
    securityProducts = Invoke-Safely { @(Get-CimInstance -Namespace root/SecurityCenter2 -ClassName AntivirusProduct | Select-Object displayName, productState, pathToSignedProductExe) }
    defender = Invoke-Safely { Get-MpComputerStatus | Select-Object AMEngineVersion, AMProductVersion, AntivirusEnabled, RealTimeProtectionEnabled, IsTamperProtected }
    processMitigation = Invoke-Safely { Get-ProcessMitigation -Name $resolvedPath | Out-String }
    systemMitigation = Invoke-Safely { Get-ProcessMitigation -System | Out-String }
    imageFileExecutionOptions = Invoke-Safely { Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\Image File Execution Options\micromamba.exe" }
    applicationEvents = Get-CrashEvents -LogName "Application" -Ids @(1000, 1001) -StartTime $eventStart
    codeIntegrityEvents = Get-CrashEvents -LogName "Microsoft-Windows-CodeIntegrity/Operational" -Ids @(3001, 3002, 3004, 3033, 3034, 3076, 3077, 3089) -StartTime $eventStart
    appLockerEvents = Get-CrashEvents -LogName "Microsoft-Windows-AppLocker/EXE and DLL" -Ids @(8002, 8003, 8004, 8021, 8022, 8028, 8029) -StartTime $eventStart
}

$parent = Split-Path -Parent $OutputPath
if ($parent) { New-Item -ItemType Directory -Path $parent -Force | Out-Null }
$result | ConvertTo-Json -Depth 10 | Set-Content -LiteralPath $OutputPath -Encoding UTF8
Write-Host "Wrote $OutputPath"
