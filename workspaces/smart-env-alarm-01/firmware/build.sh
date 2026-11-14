#!/bin/sh
# Standalone ARM-GCC Build Script for Smart-Env-Alarm-01 (STM32G030F6P6)
set -e

CD_DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$CD_DIR"

CC="${CC:-arm-none-eabi-gcc}"
OBJCOPY="${OBJCOPY:-arm-none-eabi-objcopy}"
SIZE="${SIZE:-arm-none-eabi-size}"
TARGET="Smart_Env_Alarm_01"
BUILD_DIR="build"

CFLAGS="-mcpu=cortex-m0plus -mthumb -DSTM32G030xx -std=c99 -ffreestanding -Os -Wall -Wextra -Werror -fdata-sections -ffunction-sections -IApp -IDrivers -ICore"
LDFLAGS="-mcpu=cortex-m0plus -mthumb -nostdlib -TCore/linker_flash.ld -Wl,--gc-sections -Wl,-Map=${BUILD_DIR}/${TARGET}.map"

SRCS="Core/startup_minimal.c Drivers/bsp_hal.c Drivers/drv_sht30.c Drivers/drv_mq2.c Drivers/drv_key.c Drivers/drv_ssd1306.c App/app_state_machine.c App/main.c"

mkdir -p "${BUILD_DIR}/Core" "${BUILD_DIR}/Drivers" "${BUILD_DIR}/App"
OBJS=""
for src in $SRCS; do
    obj="${BUILD_DIR}/${src%.c}.o"
    $CC $CFLAGS -c "$src" -o "$obj"
    OBJS="$OBJS $obj"
done

$CC $OBJS $LDFLAGS -lgcc -o "${BUILD_DIR}/${TARGET}.elf"
$OBJCOPY -O ihex "${BUILD_DIR}/${TARGET}.elf" "${BUILD_DIR}/${TARGET}.hex"
$OBJCOPY -O binary "${BUILD_DIR}/${TARGET}.elf" "${BUILD_DIR}/${TARGET}.bin"
$SIZE "${BUILD_DIR}/${TARGET}.elf"
