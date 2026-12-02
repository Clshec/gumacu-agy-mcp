param([switch]$SelfTest, [string]$RuntimeDirectory = "")
$ErrorActionPreference = 'Stop'
$runtime = if ($RuntimeDirectory) { [IO.Path]::GetFullPath($RuntimeDirectory) } else { [IO.Path]::GetFullPath((Join-Path $PSScriptRoot '../../gumacu-tunnel-runtime')) }
$file = Join-Path $runtime $(if ($SelfTest) {'console-self-test.tmp'} else {'key.dpapi'})
$stage = 'input'
$secret = $null
$temp = $file + ".new-" + [Guid]::NewGuid().ToString("N")
try {
    if ($SelfTest) {
        $secret = ConvertTo-SecureString 'dummy-gumacu-console-test' -AsPlainText -Force
    } else {
        Write-Host 'Alf Control secure key entry. Do not paste the key in chat.'
        Write-Host 'Paste the dedicated Tunnels Read + Use key below, then press Enter.'
        $secret = Read-Host 'Key (hidden)' -AsSecureString
    }
    if ($secret.Length -lt 25) { throw 'Key is too short' }
    $stage = 'encrypt'
    $encrypted = ConvertFrom-SecureString -SecureString $secret
    $stage = 'write'
    [IO.Directory]::CreateDirectory($runtime) | Out-Null
    [IO.File]::WriteAllText($temp, $encrypted)
    $stage = 'permissions'
    $acl = New-Object Security.AccessControl.FileSecurity
    $acl.SetAccessRuleProtection($true,$false)
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User
    $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl','Allow')))
    Set-Acl -LiteralPath $temp -AclObject $acl
    $stage = 'verify'
    $restored = Get-Content -LiteralPath $temp -Raw | ConvertTo-SecureString
    if ($restored.Length -ne $secret.Length) { throw 'Verification failed' }
    $restored.Dispose()
    if (Test-Path -LiteralPath $file) {
        [IO.File]::Replace($temp, $file, [NullString]::Value)
    } else {
        [IO.File]::Move($temp, $file)
    }
    $finalAcl = New-Object Security.AccessControl.FileSecurity
    $finalAcl.SetAccessRuleProtection($true,$false)
    $finalAcl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule($sid,'FullControl','Allow')))
    [IO.File]::SetAccessControl($file, $finalAcl)
    if ($SelfTest) {
        Remove-Item -LiteralPath $file
        Write-Output 'console_secure_storage_test=passed'
    } else {
        Write-Host 'SAVED SECURELY. The watchdog can reconnect using the new key.' -ForegroundColor Green
        [void](Read-Host 'Press Enter to close')
    }
} catch {
    if ($SelfTest) { throw }
    Write-Host ('SAVE FAILED AT: ' + $stage + '. No key was logged.') -ForegroundColor Red
    [void](Read-Host 'Press Enter to close')
} finally {
    if ($secret) { $secret.Dispose() }
    if (Test-Path -LiteralPath $temp) { Remove-Item -LiteralPath $temp -Force }
    $encrypted = $null
}
