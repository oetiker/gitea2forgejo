#!/bin/sh
# Generates tests/fixtures/crypto_vectors.json with the real Go code of
# Gitea 1.27.3 and Forgejo 16.0.5. Keys are synthetic test keys only.
set -eu
SRC=${G2F_SRC:?set it to a directory with the source trees gitea/ (v1.27.3) and forgejo/ (v16.0.5)}
HERE=$(cd "$(dirname "$0")" && pwd)
OUT=$HERE/../../tests/fixtures/crypto_vectors.json
TMP=$(mktemp -d)
trap 'rm -r "$TMP"' EXIT
mkdir -p "$SRC/gitea/cmd/g2fvec" "$SRC/forgejo/cmd/g2fvec"
cp "$HERE/gitea_main.go" "$SRC/gitea/cmd/g2fvec/main.go"
cp "$HERE/forgejo_main.go" "$SRC/forgejo/cmd/g2fvec/main.go"
gorun() {  # --cpus 2: this container runs alone, never next to pytest or other containers
  tree=$1; shift
  podman run --rm --cpus 2 --memory 4g -e GOFLAGS=-mod=mod -e GOMAXPROCS=2 \
    -v "$tree":/src:Z -v g2f-gomod:/go/pkg/mod -w /src \
    docker.io/library/golang:1.26 go run ./cmd/g2fvec "$@"
}
gorun "$SRC/gitea" > "$TMP/gitea.json"
: > "$TMP/forgejo.jsonl"
for k in "g2f-test-key-1" '!#@FDEWREWR&*('; do gorun "$SRC/forgejo" "$k" >> "$TMP/forgejo.jsonl"; done
python3 - "$TMP" "$OUT" <<'PY'
import json, sys, pathlib
tmp, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
fj = [v for line in (tmp / "forgejo.jsonl").read_text().splitlines() if line for v in json.loads(line)]
out.write_text(json.dumps({"gitea": json.loads((tmp / "gitea.json").read_text()), "forgejo": fj}, indent=1) + "\n")
PY
echo "wrote $OUT"
