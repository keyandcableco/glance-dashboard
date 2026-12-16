#!/bin/bash
# Build the Glance Zephyr app with MCUboot, signed with our key (kept outside this public repo).
# Output, in the build folder:
#   glance-full.hex                    MCUboot + the signed app, for glance_flash.py write (over SWD)
#   app/zephyr/zephyr.signed.bin       an update image for MCUboot's second slot (over Bluetooth later)
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
key="$HOME/glance-clock-swd/keys/glance-mcuboot-p256.pem"
build="${1:-$here/build}"   # west build -p: this folder is wiped first
app="${APP:-$here/app}"      # APP=folder builds another copy of the app (test variants)
[ -r "$key" ] || { echo "signing key not found: $key" >&2; exit 2; }
nrfutil sdk-manager toolchain launch --ncs-version v3.4.3 -- bash -c "
  cd \$HOME/ncs/v3.4.3 && west build -p -b glance_clock -d '$build' '$app' --sysbuild -- \
    -DBOARD_ROOT='$here' -DSB_CONFIG_BOOT_SIGNATURE_KEY_FILE=\\\"$key\\\""
# One image: MCUboot at 0, the signed app at 0xC000. Neither carries UICR: Nordic's SystemInit
# writes NFCPINS and PSELRESET at first boot (one extra reset). Any byte both set must agree.
"$HOME/.venvs/glance-swd/bin/python" - "$build" "$(basename "$app")" <<'EOF'
import sys
from intelhex import IntelHex
b, name = sys.argv[1], sys.argv[2]   # sysbuild names the app image after its folder
full = IntelHex(b + "/mcuboot/zephyr/zephyr.hex")
app = IntelHex(b + "/" + name + "/zephyr/zephyr.signed.hex")
both = set(full.addresses()) & set(app.addresses())
clash = [a for a in both if full[a] != app[a]]
if clash:
    sys.exit("MCUboot and the app disagree at %d byte(s), first 0x%X" % (len(clash), min(clash)))
full.merge(app, overlap="ignore")
full.write_hex_file(b + "/glance-full.hex")
print("glance-full.hex:", ", ".join("0x%X-0x%X" % s for s in full.segments()))
EOF
