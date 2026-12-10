#!/usr/bin/env bash
# Step 3: build the OSRM routing graph (car profile, MLD algorithm) and start the server.
#
# Usage: bash pipeline/osrm.sh <state_id> [prepare|serve|all]
# Writes the exact Docker image used to work/<state>/osrm/image.txt (for the run log).
set -euo pipefail

STATE="$1"
MODE="${2:-all}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
WORK="${HA_WORK:-$ROOT/work}"
DIR="$WORK/$STATE/osrm"

read_setting() { python3 -c "import yaml,sys;print(yaml.safe_load(open('$ROOT/config/settings.yml'))['$1'])"; }
IMG="$(read_setting osrm_image)"
IMG_FALLBACK="$(read_setting osrm_image_fallback)"
THREADS="$(nproc)"

if ! docker pull "$IMG"; then
  echo "Pinned image $IMG not available; using $IMG_FALLBACK"
  IMG="$IMG_FALLBACK"
  docker pull "$IMG"
fi
DIGEST="$(docker inspect --format '{{index .RepoDigests 0}}' "$IMG" 2>/dev/null || echo "$IMG")"
echo "$DIGEST" > "$DIR/image.txt"
echo "OSRM image: $DIGEST"

run() { docker run --rm -v "$DIR:/data" "$IMG" "$@"; }

if [[ "$MODE" == "prepare" || "$MODE" == "all" ]]; then
  if [[ ! -f "$DIR/region.osrm.mldgr" ]]; then
    run osrm-extract -p /opt/car.lua /data/region.osm.pbf --threads "$THREADS"
    rm -f "$DIR/region.osm.pbf"            # free disk; the .osrm files are all we need now
    run osrm-partition /data/region.osrm --threads "$THREADS"
    run osrm-customize /data/region.osrm --threads "$THREADS"
  else
    echo "OSRM graph already prepared"
  fi
fi

if [[ "$MODE" == "serve" || "$MODE" == "all" ]]; then
  docker rm -f osrm >/dev/null 2>&1 || true
  docker run -d --name osrm -p 5000:5000 -v "$DIR:/data" "$IMG" \
    osrm-routed --algorithm mld --max-table-size 100000 --threads "$THREADS" /data/region.osrm
  for i in $(seq 1 120); do
    if curl -sf "http://localhost:5000/nearest/v1/driving/0,0" >/dev/null 2>&1 || \
       curl -s "http://localhost:5000/nearest/v1/driving/0,0" | grep -q '"code"'; then
      echo "OSRM is up"; exit 0
    fi
    sleep 5
  done
  echo "OSRM did not start"; docker logs osrm | tail -50; exit 1
fi
