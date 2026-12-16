cmake_minimum_required(VERSION 3.20.0)

find_package(Zephyr REQUIRED HINTS $ENV{ZEPHYR_BASE})
project(glance_app)

target_sources(app PRIVATE src/main.c src/display.c src/face.c src/hands.c src/sound.c src/health.c
                   src/sensors.c src/timers.c src/messages.c src/shows.c)
