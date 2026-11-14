# Makefile for Smart-Env-Alarm-01 (STM32G030F6P6, Cortex-M0+)
TARGET    = Smart_Env_Alarm_01
BUILD_DIR = build

CC      = arm-none-eabi-gcc
OBJCOPY = arm-none-eabi-objcopy
OBJDUMP = arm-none-eabi-objdump
SIZE    = arm-none-eabi-size

CFLAGS  = -mcpu=cortex-m0plus -mthumb -DSTM32G030xx -std=c99 -ffreestanding -Os \
          -Wall -Wextra -Werror -fdata-sections -ffunction-sections \
          -IApp -IDrivers -ICore

LDFLAGS = -mcpu=cortex-m0plus -mthumb -nostdlib -lgcc -TCore/linker_flash.ld \
          -Wl,--gc-sections -Wl,-Map=$(BUILD_DIR)/$(TARGET).map

SRCS = Core/startup_minimal.c \
       Drivers/bsp_hal.c \
       Drivers/drv_sht30.c \
       Drivers/drv_mq2.c \
       Drivers/drv_key.c \
       Drivers/drv_ssd1306.c \
       App/app_state_machine.c \
       App/main.c

OBJS = $(patsubst %.c,$(BUILD_DIR)/%.o,$(SRCS))

.PHONY: all clean size

all: $(BUILD_DIR)/$(TARGET).elf $(BUILD_DIR)/$(TARGET).hex $(BUILD_DIR)/$(TARGET).bin size

$(BUILD_DIR)/%.o: %.c Drivers/bsp_pinout.h
	@mkdir -p $(dir $@)
	$(CC) $(CFLAGS) -c $< -o $@

$(BUILD_DIR)/$(TARGET).elf: $(OBJS) Core/linker_flash.ld
	$(CC) $(OBJS) $(LDFLAGS) -o $@

$(BUILD_DIR)/$(TARGET).hex: $(BUILD_DIR)/$(TARGET).elf
	$(OBJCOPY) -O ihex $< $@

$(BUILD_DIR)/$(TARGET).bin: $(BUILD_DIR)/$(TARGET).elf
	$(OBJCOPY) -O binary $< $@

size: $(BUILD_DIR)/$(TARGET).elf
	$(SIZE) $<

clean:
	rm -rf $(BUILD_DIR)
