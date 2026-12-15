# Glance Clock test firmware. `make` builds hello.hex (flash image plus its UICR words).
CC = arm-none-eabi-gcc
OBJCOPY = arm-none-eabi-objcopy
SIZE = arm-none-eabi-size
CFLAGS = -mcpu=cortex-m4 -mthumb -mfloat-abi=soft -Os -g -Wall -Wextra -Werror \
         -ffreestanding -ffunction-sections -fdata-sections
LDFLAGS = -nostdlib -nostartfiles -T hello.ld -Wl,--gc-sections -Wl,-Map=hello.map

hello.hex: hello.elf
	$(OBJCOPY) -O ihex $< $@
	$(SIZE) $<

hello.elf: main.c uicr.c hello.ld
	$(CC) $(CFLAGS) $(LDFLAGS) -o $@ main.c uicr.c

clean:
	mv -f hello.elf hello.hex hello.map /tmp/ 2>/dev/null || true

.PHONY: clean
