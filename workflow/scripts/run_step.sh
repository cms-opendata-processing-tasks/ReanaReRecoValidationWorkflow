#!/bin/bash
# What a step rule runs, in the workspace: one cmsRun step of one job.
#
#   run_step.sh --step reco --job 1 --events 500 --plan job_inputs.txt --mgm root://eoscms.cern.ch
#   run_step.sh --step pat --job 1 --events 500 --input file:results/reco_1.root
#       [--input <file or URL>]      first step: instead of the plan's file (e.g. a staged copy)
#       [--cache-file results/cache/job_1.txt]   skip cmsRun if the cache has the output
#       [--reana-compat 0.9]         REANA 0.9.4 workarounds (reana094_compat.sh)
#
# The first step reads its file and lumi ranges from its line of the plan
# (plan_inputs.py). Writes results/<step>_<job>.root, its log in
# step_logs/<step>_<job>.log, time, memory and hardware in results/metrics/,
# and results/<step>_<job>_confirm.txt when done. Each pass's data formats,
# "<input> <output>", go in results/metrics/<pass>_<job>.tier, for the logs
# and metrics. The events the first step read from the plan's file go in
# results/metrics/input_<job>.events, for the comparison (processed_events.py).
#
# A step runs the cmsRun passes recipe/<step>.passes lists ("<pass> <recipe>"
# per line, resolve_recipe.py): usually only itself, but a rereco of prompt
# RECO first runs a prompt reco pass, whose output the step then reads.
set -e

PLAN=""
INPUT=""
MGM=""
CACHE_FILE=""
COMPAT=""
while [ $# -gt 0 ]; do
    case $1 in
        --step) STEP=$2 ;;
        --job) JOB=$2 ;;
        --events) EVENTS=$2 ;;
        --plan) PLAN=$2 ;;
        --input) INPUT=$2 ;;
        --mgm) MGM=$2 ;;
        --cache-file) CACHE_FILE=$2 ;;
        --reana-compat) COMPAT=$2 ;;
        *) echo "Unknown argument $1" >&2; exit 2 ;;
    esac
    shift 2
done
: "${STEP:?--step}" "${JOB:?--job}" "${EVENTS:?--events}"

SCRIPTS=$(cd "$(dirname "$0")" && pwd)
CONFIRM=results/${STEP}_${JOB}_confirm.txt
STEP_LOG=step_logs/${STEP}_${JOB}.log
mkdir -p results/metrics step_logs
# A crashed cmsRun's core file is several GB.
ulimit -c 0
# Conditions (Frontier) from batch nodes go through the CERN proxy.
export FRONTIER_PROXY=${FRONTIER_PROXY:-http://ca-proxy.cern.ch:3128}

if [ "$COMPAT" = "0.9" ]; then
    # shellcheck source=reana094_compat.sh
    source "$SCRIPTS/reana094_compat.sh"
    compat_begin
fi

finish() {   # finish <exit status>
    if [ "$COMPAT" = "0.9" ]; then compat_end; fi
    exit "$1"
}

fail() {   # fail <message>
    echo "[ERROR] $1"
    if [ "$COMPAT" = "0.9" ]; then
        compat_fail "$1"
        finish 0
    fi
    finish 1
}

# Cache (cache_lookup): "skip" or "restored" means the output is taken care of.
if [ -n "$CACHE_FILE" ] && [ -f "$CACHE_FILE" ]; then
    CACHE_STATUS=$(sed -n "s/^$STEP \([a-z]*\) .*/\1/p" "$CACHE_FILE")
    if [ -n "$CACHE_STATUS" ] && [ "$CACHE_STATUS" != "run" ]; then
        echo "$STEP of job $JOB: $CACHE_STATUS from the cache, not running cmsRun"
        echo "$STEP step $CACHE_STATUS from cache" > "$CONFIRM"
        finish 0
    fi
fi

# tier_of <input>: the data format of an input, from the .tier file of the
# pass that wrote it or else from its path (/store/data/<era>/<dataset>/RAW/...).
tier_of() {
    case $1 in
        file:results/*)
            local f
            f=results/metrics/$(basename "${1#file:}" .root).tier
            if [ -s "$f" ]; then cut -d' ' -f2 "$f"; else echo "?"; fi ;;
        *) echo "$1" | tr / '\n' | grep -m1 -xE 'RAW|RAW-RECO|RECO|AOD|MINIAOD|NANOAOD|FEVT|FEVTDEBUG|USER' || echo "?" ;;
    esac
}

LUMIS=""
PLAN_PATH=""
if [ -n "$PLAN" ]; then
    # This job's line of the plan: "<path>[<TAB><lumi ranges>]".
    LINE=$(sed -n "${JOB}p" "$PLAN")
    [ -n "$LINE" ] || fail "No input for job $JOB in $PLAN"
    LUMIS=$(echo "$LINE" | cut -s -f2)
    PLAN_PATH=$(echo "$LINE" | cut -f1)
    INPUT=${INPUT:-$MGM/$PLAN_PATH}
fi

PASSES=recipe/$STEP.passes
[ -s "$PASSES" ] || fail "No passes for $STEP in $PASSES"

# The CPU vendor can change the output at float level: record it.
HOST_LINE=$(printf '%s\t%s\t%s\t%s\tran' "$(hostname)" "$(grep -m1 '^vendor_id' /proc/cpuinfo | cut -d: -f2 | xargs)" \
    "$(grep -m1 '^model name' /proc/cpuinfo | cut -d: -f2 | xargs)" "$(nproc)")

: > "$STEP_LOG"
STATUS=0
FAILED_PASS=""
INTERMEDIATE=""
PASS_INPUT=$INPUT
PASS_LUMIS=$LUMIS
# Only the pass that reads the plan's file lists the events it read.
EVENTS_READ=${PLAN:+results/metrics/input_${JOB}.events}
# The plan's path names the format; a staged copy's doesn't.
PASS_TIER=$(tier_of "${PLAN_PATH:-$INPUT}")
FORMATS=""
STEP_FORMATS=""
while read -r PASS RECIPE; do
    [ -n "$PASS" ] || continue
    FORMATS="$PASS_TIER -> ?"
    echo "=== $STEP step, $PASS pass, job $JOB: $PASS_TIER input ===" >> "$STEP_LOG"
    echo "$HOST_LINE" > "results/metrics/${PASS}_${JOB}.host"
    # The work area goes in its own temporary directory, removed even after a failure.
    WORK_TMP=$(mktemp -d)
    TMPDIR=$WORK_TMP /usr/bin/time -f "%e\t%M" -o "results/metrics/${PASS}_${JOB}.tsv" \
        bash "$SCRIPTS/cmsrun_step.sh" --step "$PASS" --job "$JOB" --recipe "$RECIPE" --input "$PASS_INPUT" \
        --events "$EVENTS" --lumis "$PASS_LUMIS" --threads 1 --input-tier "$PASS_TIER" \
        ${EVENTS_READ:+--events-read "$EVENTS_READ"} >> "$STEP_LOG" 2>&1 || STATUS=$?
    rm -rf "$WORK_TMP"
    if [ "$STATUS" != "0" ]; then FAILED_PASS=$PASS; break; fi
    EVENTS_READ=""
    PASS_TIER=$(tier_of "file:results/${PASS}_${JOB}.root")
    FORMATS="$(cut -d' ' -f1 "results/metrics/${PASS}_${JOB}.tier") -> $PASS_TIER"
    STEP_FORMATS="${STEP_FORMATS:+$STEP_FORMATS, }$FORMATS"
    if [ "$PASS" != "$STEP" ]; then
        # The next pass reads all of this one's events.
        INTERMEDIATE="$INTERMEDIATE results/${PASS}_${JOB}.root"
        PASS_INPUT=file:results/${PASS}_${JOB}.root
        PASS_LUMIS=""
    fi
done < "$PASSES"
# shellcheck disable=SC2086
[ -z "$INTERMEDIATE" ] || rm -f $INTERMEDIATE
cat "$STEP_LOG"

[ "$STATUS" = "0" ] || fail "$FAILED_PASS pass ($FORMATS) of $STEP, job $JOB, failed with status $STATUS, see $STEP_LOG"
echo "$STEP step done: $STEP_FORMATS" > "$CONFIRM"
echo "$STEP step, job $JOB: $STEP_FORMATS"
finish 0
