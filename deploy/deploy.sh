#!/usr/bin/env bash
# 현재 폴더의 파일을 OCI 서버로 올리고 서버에서 이미지를 빌드해 띄운다 (서버가 arm64 라 서버에서 빌드).
#   deploy/deploy.sh
set -euo pipefail
HOST=${DEPLOY_HOST:-ubuntu@144.24.68.147}
KEY=${DEPLOY_KEY:-$HOME/.ssh/oci_key}
ROOT=$(cd "$(dirname "$0")/.." && pwd)

python3 "$ROOT/test_server.py"
echo "▶ 전송"
ssh -i "$KEY" "$HOST" 'mkdir -p ~/today-word'
rsync -az -e "ssh -i $KEY" "$ROOT"/{server.py,index.html,seed.json,Dockerfile} "$ROOT/deploy/docker-compose.yml" "$HOST:today-word/"
echo "▶ 빌드 · 기동"
ssh -i "$KEY" "$HOST" 'cd ~/today-word && docker compose up -d --build && docker image prune -f >/dev/null &&
  for i in $(seq 1 20); do docker compose exec -T today-word python -c "import urllib.request as u; u.urlopen(\"http://localhost:8000/\")" 2>/dev/null && { echo "✔ UP"; exit 0; }; sleep 1; done; docker compose logs --tail 30; exit 1'
