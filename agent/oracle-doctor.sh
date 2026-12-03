# checks everything that's gone wrong (or could) on oracle. exit 1 on any FAIL.
# ORACLE_MODELS / ORACLE_UNITS come from nix
set -u
fails=0
warns=0
ok() { printf 'ok    %s\n' "$*"; }
warn() { printf 'warn  %s\n' "$*"; warns=$((warns + 1)); }
fail() { printf 'FAIL  %s\n' "$*"; fails=$((fails + 1)); }

if [ -n "${ORACLE_GPU:-}" ]; then
  temp=$(nvidia-smi --query-gpu=temperature.gpu --format=csv,noheader,nounits 2>/dev/null)
  if [ -z "$temp" ]; then fail "nvidia-smi doesn't see the gpu"; elif [ "$temp" -lt 85 ]; then ok "gpu ${temp}C"; else warn "gpu ${temp}C"; fi
fi

# with the experts on the cpu it gets to ~94C under a long load
for h in /sys/class/hwmon/hwmon*; do
  if [ "$(cat "$h/name")" = coretemp ]; then
    cpu=$(($(cat "$h/temp1_input") / 1000))
    [ "$cpu" -lt 95 ] && ok "cpu package ${cpu}C" || warn "cpu package ${cpu}C, close to its 100C limit"
  fi
done

# services
for u in $ORACLE_UNITS; do
  if systemctl is-active -q "$u"; then ok "$u"; else fail "$u is $(systemctl is-active "$u")"; fi
done
failed=$(systemctl --failed --no-legend --plain | awk '{print $1}' | tr '\n' ' ')
[ -z "$failed" ] && ok "no failed units" || fail "failed units: $failed"

# the api answers, and only with the key
code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' http://127.0.0.1:8012/v1/models)
[ "$code" = 401 ] && ok "llama api refuses requests without the key" || fail "llama api without key answered $code"
if [ -r /etc/secrets/llama-api-key ]; then
  code=$(printf 'header = "Authorization: Bearer %s"\n' "$(cat /etc/secrets/llama-api-key)" |
    curl -s -m 10 --config - -o /dev/null -w '%{http_code}' http://127.0.0.1:8012/v1/models)
  [ "$code" = 200 ] && ok "llama api answers with the key" || fail "llama api with key answered $code"
fi
for p in 8020 8021; do
  code=$(curl -s -m 10 -o /dev/null -w '%{http_code}' "http://127.0.0.1:$p/mcp")
  [ "$code" = 401 ] && ok "agent tools on $p need their token" || fail "agent tools on $p answered $code"
done

# speech: active isn't enough, piper once sat active and hung for days on a
# voice download. ask each one what it has, like hass does. the server keeps
# the connection open, so read the header and then exactly its data
wyoming_info() {
  local head='' data=''
  exec 3<>"/dev/tcp/127.0.0.1/$1" || return 1
  printf '{"type": "describe"}\n' >&3
  if IFS= read -r -t 5 head <&3 && [[ "$head" =~ \"data_length\":\ *([0-9]+) ]]; then
    LC_ALL=C IFS= read -r -t 5 -N "${BASH_REMATCH[1]}" data <&3
  fi
  exec 3<&-
  printf '%s\n%s' "$head" "$data"
}
for s in $ORACLE_WYOMING; do
  name=${s%%:*} port=${s##*:}
  info=$(wyoming_info "$port" 2>/dev/null)
  if ! [[ "$info" =~ \"type\":\ *\"info\" ]]; then
    fail "$name on $port doesn't answer (hung?): systemctl restart the wyoming $name unit"
  elif [ "$name" = piper ] && [[ "$info" != *"\"$ORACLE_VOICE\""* ]]; then
    fail "piper doesn't offer its default voice $ORACLE_VOICE"
  else
    ok "$name answers on $port"
  fi
done

for m in $ORACLE_MODELS; do
  [ -s "$m" ] && ok "model $(basename "$m")" || warn "model missing: $(basename "$m") (llama-models-download)"
done

# the mail backup, once it has a token: hourly, so one missed run is fine
shopt -s nullglob
tokens=(/var/lib/mail-sync/tokens/*.json)
shopt -u nullglob
if [ ${#tokens[@]} = 0 ]; then
  ok "mail backup not set up yet"
else
  # last-ok is the last run that indexed; each account's own state is beside it
  last=$(cat /var/lib/mail-sync/last-ok 2>/dev/null || echo 0)
  age=$((($(date +%s) - last) / 60))
  if [ "$last" != 0 ] && [ "$age" -le 180 ]; then
    ok "mail sync ran ${age}min ago (${#tokens[@]} accounts)"
  else
    warn "mail sync last ran $([ "$last" = 0 ] && echo never || echo "${age}min ago"): journalctl -u mail-sync"
  fi
  for s in /var/lib/mail-sync/status/*; do
    [ -f "$s" ] || continue
    st=$(cat "$s")
    [ "$st" = ok ] && ok "mail: $(basename "$s") syncs" || warn "mail: $(basename "$s"): $st"
  done
fi

# disk, time
use=$(df --output=pcent / | tail -1 | tr -dc 0-9)
[ "$use" -lt 85 ] && ok "disk ${use}% used" || warn "disk ${use}% used"
[ "$(timedatectl show -p NTPSynchronized --value)" = yes ] && ok "clock synced" || warn "clock not synced"

# the host's own (services.oracle.doctor.extraChecks)
[ -n "${ORACLE_DOCTOR_EXTRA:-}" ] && . "$ORACLE_DOCTOR_EXTRA"

printf '\n%d failed, %d warnings\n' "$fails" "$warns"
[ "$fails" = 0 ]
