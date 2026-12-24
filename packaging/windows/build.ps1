$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.IO.Compression, System.IO.Compression.FileSystem
Push-Location "$PSScriptRoot\..\.."
try {
    $target = 'x86_64-pc-windows-msvc'
    $sysroot = rustc --print sysroot
    if ($LASTEXITCODE) { throw 'Cannot find the Rust sysroot' }
    cargo rustc --locked --release --target $target --target-dir target -- "--remap-path-prefix=$sysroot=/rust" "--remap-path-prefix=$PWD=." -C target-feature=+crt-static -C link-arg=/PDBALTPATH:%_PDB%
    if ($LASTEXITCODE) { throw 'Solver build failed' }

    $version = (Select-String -Path Cargo.toml -Pattern '^version = "(\d+\.\d+\.\d+)"').Matches.Groups[1].Value
    if (!$version) { throw 'Missing release version' }
    $out = (New-Item -ItemType Directory -Force target/release-assets).FullName
    $base = "$out\FluxScope-v$version"
    $setup = "$base-KiCad-Setup-x64.exe"
    $plugin = "$base-KiCad-x64.zip"
    $portable = "$base-windows-x64.zip"
    $files = @('__init__.py','plugin.py','coupling.py','icon.png') | ForEach-Object {
        Get-Item "kicad-plugin\fluxscope\$_"
    }
    $solver = Get-Item "target\$target\release\fluxscope.exe"
    $files += $solver

    $resources = $files | ForEach-Object { "/resource:$($_.FullName),$($_.Name)" }
    $info = "$PWD\target\InstallerVersion.cs"
    "[assembly: System.Reflection.AssemblyVersion(""$version.0"")]" | Set-Content $info -Encoding ASCII
    $csc = "$env:WINDIR\Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    & $csc /nologo /target:winexe /platform:x64 /optimize+ "/out:$setup" @resources $info "$PSScriptRoot\Installer.cs"
    if ($LASTEXITCODE) { throw 'Installer build failed' }

    foreach ($archive in $plugin, $portable) {
        $stream = [IO.File]::Create($archive)
        try {
            $zip = [IO.Compression.ZipArchive]::new($stream, [IO.Compression.ZipArchiveMode]::Create)
            try {
                foreach ($file in $files) {
                    $entry = "fluxscope/$($file.Name)"
                    if ($archive -eq $portable) {
                        if ($file.Name -ne $solver.Name) { continue }
                        $entry = $solver.Name
                    }
                    [void][IO.Compression.ZipFileExtensions]::CreateEntryFromFile($zip, $file.FullName, $entry)
                }
            } finally { $zip.Dispose() }
        } finally { $stream.Dispose() }
    }
    & "$PSScriptRoot\test-installer.ps1" $setup $files
    Get-FileHash -Algorithm SHA256 -Path $setup,$plugin,$portable | ForEach-Object {
        "$($_.Hash.ToLowerInvariant())  $(Split-Path $_.Path -Leaf)"
    } | Set-Content "$out\SHA256SUMS.txt" -Encoding ASCII
    Get-Content "$out\SHA256SUMS.txt"
} finally { Pop-Location }
