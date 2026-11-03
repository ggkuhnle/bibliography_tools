#!/usr/bin/env bash
set -euo pipefail

OUTPUT="output"
HOST="gunter@kuhnle.co.uk"

CONFIG="${1:-config.json}"
PREFIX=$(python3 -c "import json,sys; print(json.load(open(sys.argv[1]))['prefix'])" "$CONFIG")
REMOTE="${HOST}:~/misc/${PREFIX}"
INDEX_REMOTE="${HOST}:~/misc/"

echo "Deploying prefix='${PREFIX}' → ${REMOTE}"

rsync -avz --progress "${OUTPUT}/${PREFIX}/" "${REMOTE}/"

echo "Deploying landing page → ${INDEX_REMOTE}"
rsync -avz --progress deploy/server_index.html "${INDEX_REMOTE}index.html"

echo "Done."
