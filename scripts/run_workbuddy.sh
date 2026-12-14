#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "$0")/.."
PATH="$PWD/.venv/bin:$PATH"
SUBSTRATE=${SUBSTRATE:-oc}
K=${K:-1}
MODE=${MODE:-parallel}
SUBSET=${SUBSET:-office}

# Refinement, judging and reporting must address the same run: read the options that select
# it from the arguments as well as the environment (the last occurrence wins, as in argparse).
seed_value=""
has_seed=0
pending=""
for arg in "$@"; do
  if [[ -n $pending ]]; then
    case "$pending" in
      seed) seed_value=$arg; has_seed=1 ;;
      k) K=$arg ;;
      mode) MODE=$arg ;;
      substrate) SUBSTRATE=$arg ;;
      subset) SUBSET=$arg ;;
    esac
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
    --subset) pending=subset ;;
    --subset=*) SUBSET=${arg#--subset=} ;;
  esac
done
run=(--bench wb --subset "$SUBSET" --substrate "$SUBSTRATE" --k "$K" --mode "$MODE")
if ((has_seed)); then run+=(--seed "$seed_value"); fi

tackle-check --bench wb --subset "$SUBSET" --substrate "$SUBSTRATE" || exit
tackle "${run[@]}" "$@"
status=$?
[[ " $* " == *" --dry-run "* ]] && exit $status
tackle-judge "${run[@]}"
judged=$?
tackle-report "${run[@]}"
exit $((status ? status : judged))
