#!/usr/bin/env bash
# HARNESS ONLY - rebuild harness/app from the read-only official extraction, then re-apply the patches.
# Never writes to official/. Use after a `git clean` or when the copy drifts.
set -eu
cd "$(dirname "$0")/../.." || exit 1

APP=harness/app

rm -rf "$APP/resources/app"
mkdir -p "$APP/resources/app" "$APP/resources/assets" "$APP/resources/neon-bridge" "$APP/app_process"

cp -a official/asar/. "$APP/resources/app/"
cp -a /home/user/oplus-wine/resources/neon-bridge/index.node "$APP/resources/neon-bridge/index.node"
if [ -d /home/user/oplus-wine/resources/assets ]; then
  cp -a /home/user/oplus-wine/resources/assets/. "$APP/resources/assets/"
fi

# "main" points at background.js in the official package.json: load the harness loader instead.
node -e '
const fs = require("fs");
const p = "harness/app/resources/app/package.json";
const j = JSON.parse(fs.readFileSync(p, "utf8"));
j.main = "harness-main.js";
fs.writeFileSync(p, JSON.stringify(j, null, 2));
'

cp -a harness/harness-main.js "$APP/resources/app/harness-main.js"

cat > "$APP/app_process/phoneCast.exe" <<'SHIM'
#!/usr/bin/env node
require(require('path').resolve(__dirname, '..', '..', 'stubs', 'phoneCast.js'));
SHIM
chmod +x "$APP/app_process/phoneCast.exe" harness/run.sh

node harness/patches/apply.js
node harness/patches/verify.js
echo "harness/app rebuilt"
