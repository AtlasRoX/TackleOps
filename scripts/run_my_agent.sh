#!/usr/bin/env bash
# Improve your own agent (my_agent/ or TACKLE_AGENT_DIR), measure it, and export it.
# Usage: scripts/run_my_agent.sh [--k N] [--mode parallel|sequential] [--substrate oc|cx]
#        [--seed N] [--out DIR] [other tackle options]
set -uo pipefail
cd "$(dirname "$0")/.."
PATH="$PWD/.venv/bin:$PATH"
SUBSTRATE=${SUBSTRATE:-oc}
K=${K:-1}
MODE=${MODE:-parallel}
OUT=${OUT:-exported-agent}

# Every step must address the same run: read the options that select it (the last wins).
seed_value=""
has_seed=0
pending=""
passthrough=()
for arg in "$@"; do
  if [[ -n $pending ]]; then
    case "$pending" in
      seed) seed_value=$arg; has_seed=1 ;;
      k) K=$arg ;;
      mode) MODE=$arg ;;
      substrate) SUBSTRATE=$arg ;;
      out) OUT=$arg; pending=""; continue ;;
    esac
    passthrough+=("$arg")
    pending=""
    continue
  fi
  case "$arg" in
    --seed) pending=seed ;;
    --seed=*) seed_value=${arg#--seed=}; has_seed=1 ;;
    --k) pending=k ;;
    --k=*) K=${arg#--k=} ;;
    --mode) pending=mode ;;
    --mode=*) MODE=${arg#--mode=} ;;
    --substrate) pending=substrate ;;
    --substrate=*) SUBSTRATE=${arg#--substrate=} ;;
    --out) pending=out; continue ;;
    --out=*) OUT=${arg#--out=}; continue ;;
  esac
  passthrough+=("$arg")
done
run=(--bench my --substrate "$SUBSTRATE" --k "$K" --mode "$MODE")
if ((has_seed)); then run+=(--seed "$seed_value"); fi

tackle-check --bench my --substrate "$SUBSTRATE" || exit
tackle "${run[@]}" "${passthrough[@]}"
status=$?
[[ " ${passthrough[*]} " == *" --dry-run "* ]] && exit $status
tackle-judge "${run[@]}"
judged=$?
tackle-report "${run[@]}"
tackle-export "${run[@]}" --out "$OUT"
exported=$?
exit $((status ? status : judged ? judged : exported))
