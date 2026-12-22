#!/bin/bash
# Creates an application password for the API of a Pi-hole and prints it with its hash as JSON, see the README of the pihole chart.
# Pi-hole stores only the hash of an application password and shows the password once, so an existing one cannot be read back
# and this creates a new one. It replaces the previous one when the hash is set as webserver.api.app_pwhash, which this does not do.
# The password of the web interface comes from PIHOLE_PASSWORD, or is asked for. It needs curl and jq.
# Usage: get-app-password.sh [-k] [-p | -H] <url of the Pi-hole, for example http://pihole.lan>
#   -k  do not verify the TLS certificate, for a self-signed one
#   -p  print only the password
#   -H  print only the hash
set -euo pipefail

usage() {
  echo "Usage: $0 [-k] [-p | -H] <url>" >&2
  exit 1
}

CURL=(curl -sf --connect-timeout 5 --max-time 30)
FIELD=
while getopts "kpH" option; do
  case $option in
    k) CURL+=(-k) ;;
    p) FIELD="password" ;;
    H) FIELD="hash" ;;
    *) usage ;;
  esac
done
shift $((OPTIND - 1))
[[ $# -eq 1 ]] || usage
API=${1%/}/api

PASSWORD=${PIHOLE_PASSWORD:-}
if [[ -z $PASSWORD ]]; then
  [[ -t 0 ]] || { echo "Set PIHOLE_PASSWORD, there is no terminal to ask on." >&2; exit 1; }
  read -rsp "Password of the Pi-hole: " PASSWORD
  echo >&2
fi

# The password goes in through stdin, so it is not in the arguments, which other users of this machine can read
if ! SID=$(printf '%s' "$PASSWORD" | jq -R '{password: .}' | "${CURL[@]}" "$API/auth" -H 'Content-Type: application/json' --data-binary @- | jq -er '.session.sid'); then
  echo "Logging in to $API failed, check the address and the password." >&2
  exit 1
fi
APP=$("${CURL[@]}" "$API/auth/app" -H "sid: $SID")

if [[ -n $FIELD ]]; then
  jq -r ".app.$FIELD" <<< "$APP"
else
  jq '.app | {password, hash}' <<< "$APP"
fi
