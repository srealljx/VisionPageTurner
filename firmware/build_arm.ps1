param([string]$ToolchainBin = '', [switch]$Wokwi, [switch]$Persistent)
if ($Persistent -and $Wokwi) { throw "Flash build requires a verified hardware target" }
$ErrorActionPreference = 'Stop'
$firmwareRoot = $PSScriptRoot
if (-not $ToolchainBin) {
    $portableBin = Join-Path $firmwareRoot 'tools/xpack-arm-none-eabi-gcc-14.2.1-1.1/bin'
    if (Test-Path -LiteralPath (Join-Path $portableBin 'arm-none-eabi-gcc.exe')) {
        $ToolchainBin = $portableBin
    } else {
        $ToolchainBin = Split-Path (Get-Command arm-none-eabi-gcc -ErrorAction Stop).Source
    }
}
$compiler = Join-Path $ToolchainBin 'arm-none-eabi-gcc.exe'
$objcopy = Join-Path $ToolchainBin 'arm-none-eabi-objcopy.exe'
$size = Join-Path $ToolchainBin 'arm-none-eabi-size.exe'
$buildDir = Join-Path $firmwareRoot 'build/stm32'
New-Item -ItemType Directory -Path $buildDir -Force | Out-Null
$artifactName = if ($Wokwi) { 'page_turner_wokwi' } elseif ($Persistent) { 'page_turner_flash' } else { 'page_turner' }
$elf = Join-Path $buildDir ($artifactName + '.elf')
$flags = @('-mcpu=cortex-m3','-mthumb','-std=c99','-Os','-g3','-Wall','-Wextra','-Werror','-pedantic','-ffreestanding','-fno-builtin','-ffunction-sections','-fdata-sections','-Wa,--noexecstack','-nostdlib')
$sources = @('core/page_turner.c','core/demo_app.c','core/serial_protocol.c','stm32/board.c','stm32/main.c','stm32/runtime.c','stm32/startup.S') | ForEach-Object { Join-Path $firmwareRoot $_ }
if ($Persistent) {
    $flags += '-DPT_PERSISTENT'
    $sources += Join-Path $firmwareRoot 'core/config_store.c'
    $sources += Join-Path $firmwareRoot 'stm32/flash_store.c'
}
if ($Wokwi) {
    $flags += '-DWOKWI_GPIO_RX'
    $sources += Join-Path $firmwareRoot 'stm32/wokwi_rx.c'
}
& $compiler @flags '-I' (Join-Path $firmwareRoot 'core') '-I' (Join-Path $firmwareRoot 'stm32') @sources '-T' (Join-Path $firmwareRoot 'stm32/stm32f103c8.ld') '-Wl,--gc-sections' "-Wl,-Map,$buildDir/$artifactName.map" '-o' $elf
if ($LASTEXITCODE -ne 0) { throw 'ARM build failed' }
& $objcopy '-O' 'ihex' $elf (Join-Path $buildDir ($artifactName + '.hex'))
if ($LASTEXITCODE -ne 0) { throw 'HEX conversion failed' }
& $objcopy '-O' 'binary' $elf (Join-Path $buildDir ($artifactName + '.bin'))
if ($LASTEXITCODE -ne 0) { throw 'BIN conversion failed' }
& $size $elf
if ($LASTEXITCODE -ne 0) { throw 'ELF inspection failed' }
Write-Output "ARM firmware ready: $elf"
