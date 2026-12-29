#!/usr/bin/env bash
# Publie le manifeste update.json et les paquets O+ Connect dans une release Gitea.
set -euo pipefail

GITEA_URL="${GITEA_URL:-https://git.lanro.eu}"
GITEA_REPO="${GITEA_REPO:-Roman/o-connect}"
GITEA_TOKEN="${GITEA_TOKEN:-}"
TAG="${TAG:-latest}"
DIST_DIR="${DIST_DIR:-dist}"

DRY_RUN=0
SIGN_ONLY=0
UPDATE_SIGN_KEY="${UPDATE_SIGN_KEY:-}"
TMP_DIR=""
API=""

usage() {
  cat <<'EOF'
Usage: packaging/publish-gitea.sh [--dry-run | --sign-only]

Publie update.json et les paquets O+ Connect (DEB/RPM) et SHA256SUMS dans une
release Gitea (API v1) : crée la release si le tag n'existe pas, remplace les
assets existants de même nom, puis envoie chaque fichier.

Variables d'environnement :
  GITEA_URL    URL de base Gitea        (défaut https://git.lanro.eu)
  GITEA_REPO   dépôt owner/nom          (défaut Roman/o-connect)
  GITEA_TOKEN  jeton d'API Gitea        (requis sauf --dry-run, jamais affiché)
  TAG          tag de la release        (défaut latest)
  DIST_DIR     dossier des artefacts    (défaut dist)

  UPDATE_SIGN_KEY  empreinte GPG pour signer update.json (optionnelle)

Options :
  --sign-only  génère update.json.asc sans publication (UPDATE_SIGN_KEY requis)
  --dry-run    affiche les actions sans aucun appel réseau
  -h, --help   affiche cette aide
EOF
}

log() { printf '%s\n' "$*"; }
die() { printf 'erreur : %s\n' "$*" >&2; exit 1; }

cleanup() {
  if [ -n "$TMP_DIR" ] && [ -d "$TMP_DIR" ]; then
    rm -rf "$TMP_DIR"
  fi
}
trap cleanup EXIT

for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --sign-only) SIGN_ONLY=1 ;;
    -h|--help) usage; exit 0 ;;
    *) printf 'option inconnue : %s\n' "$arg" >&2; usage >&2; exit 2 ;;
  esac
done

command -v python3 >/dev/null 2>&1 || die "python3 introuvable"

[ -d "$DIST_DIR" ] || die "dossier introuvable : ${DIST_DIR}"
MANIFEST="${DIST_DIR}/update.json"
[ -f "$MANIFEST" ] || die "manifeste introuvable : ${MANIFEST}"

python3 - "$MANIFEST" <<'PY' || die "manifeste invalide : ${MANIFEST}"
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        data = json.load(fh)
except Exception as exc:  # noqa: BLE001
    print(f"JSON illisible : {exc}", file=sys.stderr)
    sys.exit(2)
if not isinstance(data, dict) or data.get("schema") != 1 or not str(data.get("version", "")).strip():
    print("manifeste invalide : schema 1 et version non vide requis", file=sys.stderr)
    sys.exit(2)
PY

if [ "$SIGN_ONLY" -eq 1 ]; then
  [ "$DRY_RUN" -eq 0 ] || die "--sign-only incompatible avec --dry-run"
  [ -n "$UPDATE_SIGN_KEY" ] || die "UPDATE_SIGN_KEY requis"
fi

files=()
shopt -s nullglob
for pattern in "oconnect_*.deb" "oconnect-*.rpm" "SHA256SUMS"; do
  matches=( "${DIST_DIR}"/$pattern )
  for f in "${matches[@]}"; do
    files+=( "$f" )
  done
done
shopt -u nullglob
if [ -n "$UPDATE_SIGN_KEY" ]; then
  [[ "$UPDATE_SIGN_KEY" =~ ^[[:xdigit:]]{40}$ ]] || die "empreinte UPDATE_SIGN_KEY invalide"
  if [ "$DRY_RUN" -eq 1 ]; then
    log "[dry-run] signature GPG de update.json"
    files+=( "${MANIFEST}.asc" )
  else
    TMP_DIR="$(mktemp -d)"
    cp -- "$MANIFEST" "$TMP_DIR/update.json"
    MANIFEST="$TMP_DIR/update.json"
    gpg --batch --armor --detach-sign --local-user "$UPDATE_SIGN_KEY" \
      --output "${MANIFEST}.asc" -- "$MANIFEST" || die "signature GPG impossible"
    if [ "$SIGN_ONLY" -eq 1 ]; then
      mv -fT -- "${MANIFEST}.asc" "$DIST_DIR/update.json.asc"
      exit 0
    fi
    files+=( "${MANIFEST}.asc" )
  fi
fi
files+=( "$MANIFEST" )

API="${GITEA_URL%/}/api/v1/repos/${GITEA_REPO}"

if [ "$DRY_RUN" -eq 1 ]; then
  log "[dry-run] cible : ${GITEA_URL%/} (dépôt ${GITEA_REPO}, tag ${TAG})"
  log "[dry-run] GET    ${API}/releases/tags/${TAG}"
  log "[dry-run] si 404 : POST ${API}/releases (création de la release ${TAG})"
  log "[dry-run] GET    ${API}/releases/{id} (liste des assets existants)"
  for f in "${files[@]}"; do
    name="$(basename "$f")"
    log "[dry-run] DELETE ${API}/releases/{id}/assets/{asset_id} si l'asset '${name}' existe"
    log "[dry-run] POST   ${API}/releases/{id}/assets?name=${name} (fichier ${f})"
  done
  log "[dry-run] terminé — aucun appel réseau effectué"
  exit 0
fi

[ -n "$GITEA_TOKEN" ] || die "GITEA_TOKEN requis (ou utiliser --dry-run)"
case "$GITEA_TOKEN" in
  *$'\n'*|*'"'*|*\\*) die "GITEA_TOKEN contient des caractères interdits" ;;
esac
command -v curl >/dev/null 2>&1 || die "curl introuvable"
[ -n "$TMP_DIR" ] || TMP_DIR="$(mktemp -d)"
CURL_CFG="${TMP_DIR}/curl.cfg"
( umask 077; printf 'header = "Authorization: token %s"\nheader = "Accept: application/json"\n' "$GITEA_TOKEN" > "$CURL_CFG" )
chmod 600 "$CURL_CFG"

api() {
  local method="$1"
  local path="$2"
  shift 2
  curl --silent --show-error --max-time "${API_MAX_TIME:-60}" \
    --config "$CURL_CFG" \
    --request "$method" \
    "$@" "${API}${path}"
}

api_upload() {
  local path="$1"
  shift
  curl --silent --show-error --connect-timeout 20 --max-time "${UPLOAD_MAX_TIME:-1800}" \
    --config "$CURL_CFG" \
    --request POST \
    "$@" "${API}${path}"
}

snippet() {
  local file="$1"
  if [ -s "$file" ]; then
    OC_TOKEN="$GITEA_TOKEN" python3 - "$file" <<'PY' 2>/dev/null || true
import os
import sys

token = os.environ.get("OC_TOKEN", "")
text = open(sys.argv[1], encoding="utf-8", errors="replace").read(300)
if token:
    text = text.replace(token, "***")
print(" ".join(text.split()))
PY
  fi
}

json_get_id() {
  python3 - "$1" <<'PY'
import json
import sys

try:
    with open(sys.argv[1], encoding="utf-8") as fh:
        data = json.load(fh)
except Exception as exc:  # noqa: BLE001
    print(f"réponse JSON illisible : {exc}", file=sys.stderr)
    sys.exit(2)
rid = data.get("id") if isinstance(data, dict) else None
if not isinstance(rid, int):
    print("champ 'id' absent de la réponse", file=sys.stderr)
    sys.exit(2)
print(rid)
PY
}

json_version() {
  python3 - "$MANIFEST" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    print(str(json.load(fh).get("version", "")).strip())
PY
}

release_id=""
tag_file="${TMP_DIR}/release-tag.json"
tag_code="$(api GET "/releases/tags/${TAG}" --output "$tag_file" --write-out '%{http_code}' || true)"
case "$tag_code" in
  200)
    release_id="$(json_get_id "$tag_file")" || die "GET release ${TAG} : réponse invalide ($(snippet "$tag_file"))"
    log "release ${TAG} trouvée (id ${release_id})"
    ;;
  404)
    release_id=""
    ;;
  *)
    die "GET release ${TAG} : échec HTTP ${tag_code:-réseau} $(snippet "$tag_file")"
    ;;
esac

if [ -z "$release_id" ]; then
  body_file="${TMP_DIR}/release-body.json"
  python3 - "$MANIFEST" "$TAG" "$body_file" <<'PY'
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    manifest = json.load(fh)
tag = sys.argv[2]
version = str(manifest.get("version", "")).strip()
published = str(manifest.get("published", "")).strip()
notes = str(manifest.get("notes", "")).strip()
lines = [f"O+ Connect {version}"]
if published:
    lines.append(f"Publié : {published}")
if notes:
    lines.append("")
    lines.append(notes)
payload = {
    "tag_name": tag,
    "name": f"O+ Connect {version}".strip(),
    "body": "\n".join(lines),
    "draft": False,
    "prerelease": False,
}
with open(sys.argv[3], "w", encoding="utf-8") as out:
    json.dump(payload, out, ensure_ascii=False)
PY
  log "création de la release ${TAG} (O+ Connect $(json_version))"
  created_file="${TMP_DIR}/release-created.json"
  create_code="$(api POST "/releases" \
    --header "Content-Type: application/json" \
    --data-binary "@${body_file}" \
    --output "$created_file" --write-out '%{http_code}' || true)"
  case "$create_code" in
    200|201)
      release_id="$(json_get_id "$created_file")" || die "création release ${TAG} : réponse invalide ($(snippet "$created_file"))"
      log "release ${TAG} créée (id ${release_id})"
      ;;
    *)
      die "création release ${TAG} : échec HTTP ${create_code:-réseau} $(snippet "$created_file")"
      ;;
  esac
fi

rel_file="${TMP_DIR}/release.json"
rel_code="$(api GET "/releases/${release_id}" --output "$rel_file" --write-out '%{http_code}' || true)"
[ "$rel_code" = "200" ] || die "GET release ${release_id} : échec HTTP ${rel_code:-réseau} $(snippet "$rel_file")"

assets_tsv="${TMP_DIR}/assets.tsv"
: >"$assets_tsv"
python3 - "$rel_file" "$assets_tsv" <<'PY' || die "liste des assets illisible ($(snippet "$rel_file"))"
import json
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    data = json.load(fh)
with open(sys.argv[2], "w", encoding="utf-8") as out:
    for asset in data.get("assets") or []:
        if isinstance(asset, dict) and isinstance(asset.get("id"), int) and isinstance(asset.get("name"), str):
            out.write(f"{asset['name']}\t{asset['id']}\n")
PY

for f in "${files[@]}"; do
  name="$(basename "$f")"
  existing_id="$(awk -F '\t' -v n="$name" '$1 == n { print $2; exit }' "$assets_tsv")"
  if [ -n "$existing_id" ]; then
    log "suppression de l'asset existant ${name} (id ${existing_id})"
    del_code="$(api DELETE "/releases/${release_id}/assets/${existing_id}" --output /dev/null --write-out '%{http_code}' || true)"
    case "$del_code" in
      200|204|404) ;;
      *) die "suppression asset ${name} : échec HTTP ${del_code:-réseau}" ;;
    esac
  fi
  enc_name="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$name")"
  upload_file="${TMP_DIR}/upload.json"
  log "envoi de ${f} → ${name}"
  up_code="$(api_upload "/releases/${release_id}/assets?name=${enc_name}" \
    --header "Expect:" \
    --form "attachment=@${f}" \
    --output "$upload_file" --write-out '%{http_code}' || true)"
  case "$up_code" in
    200|201) ;;
    *) die "envoi asset ${name} : échec HTTP ${up_code:-réseau} $(snippet "$upload_file")" ;;
  esac
done

log "publication terminée : release ${TAG} (id ${release_id}) — ${#files[@]} fichier(s)"
