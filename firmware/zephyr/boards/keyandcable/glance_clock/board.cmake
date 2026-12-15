# Programming goes through glance_flash.py (family clock only, with its backup and image gates),
# not `west flash`. The pyocd runner is listed so `west debug` can attach.
board_runner_args(pyocd "--target=nrf52832" "--frequency=4000000")
include(${ZEPHYR_BASE}/boards/common/pyocd.board.cmake)
