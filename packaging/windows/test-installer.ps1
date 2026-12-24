param([string]$Setup, [IO.FileInfo[]]$Files)
$ErrorActionPreference = 'Stop'
$installer = [Reflection.Assembly]::Load([IO.File]::ReadAllBytes($Setup)).GetType('Installer', $true)
$root = "$PSScriptRoot\..\..\target\setup-test-$([guid]::NewGuid())"
$root = [IO.Path]::GetFullPath($root)
foreach ($version in '9.0','10.0') {
    $scripting = "$root\Test Documents\KiCad\$version\scripting"
    $installed = "$scripting\plugins\fluxscope"
    if ($installer::Install($scripting)) { throw 'Unexpected backup on fresh install' }
    'old' | Set-Content "$installed\plugin.py"
    $backup = $installer::Install($scripting)
    if ((Get-Content "$backup\plugin.py") -ne 'old') { throw 'Backup failed' }
    # Missing staging directory simulates failure after the backup rename.
    try {
        $installer::Activate($scripting, "$root\missing")
        throw 'Expected activation failure'
    } catch [IO.DirectoryNotFoundException] { }
    if (@(Get-ChildItem $installed -Force).Count -ne 5) { throw 'Unexpected plugin contents' }
    foreach ($file in $Files) {
        if ((Get-FileHash "$installed\$($file.Name)").Hash -ne (Get-FileHash $file.FullName).Hash) {
            throw "Incorrect payload or failed rollback for $($file.Name)"
        }
    }
}
Write-Host "Installation, update, backup and rollback passed in $root"
