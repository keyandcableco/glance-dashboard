# Built into every image for this board, MCUboot included.
zephyr_library()
zephyr_library_sources(wdt_feed.c pins_init.c)
