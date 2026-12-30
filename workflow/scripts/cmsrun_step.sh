#!/bin/bash
# Runs one cmsRun step of one job in a fresh CMSSW area and copies its output
# to <out_dir>/<step>_<job>.root. Also usable by hand, e.g. on lxplus:
#
#   cmsrun_step.sh --step reco --job 1 --recipe recipe/reco.sh \
#       --input root://eoscms.cern.ch//eos/cms/store/.../file.root --events 10 \
#       [--lumis 278820:1-278820:20] [--threads 1] [--out-dir results] [--input-tier RAW] \
#       [--events-read results/metrics/input_1.events]
#
# The recipe (release, arch, global tag, config) is a recipe/<step>.sh file
# written by resolve_recipe.py. Exits non-zero if cmsRun fails or processes no event.
# Writes <out_dir>/metrics/<step>_<job>.tier, "<input format> <output format>"
# (the output's from the config's kept output module, customise_step.py).
# --events-read: also write the events cmsRun read there (processed_events.py).
set -e

THREADS=""
LUMIS=""
OUT_DIR=results
INPUT_TIER="?"
EVENTS_READ=""
while [ $# -gt 0 ]; do
    case $1 in
        --step) STEP=$2 ;;
        --job) JOB=$2 ;;
        --recipe) RECIPE=$2 ;;
        --input) INPUT=$2 ;;
        --events) EVENTS=$2 ;;
        --lumis) LUMIS=$2 ;;
        --threads) THREADS=$2 ;;
        --out-dir) OUT_DIR=$2 ;;
        --input-tier) INPUT_TIER=$2 ;;
        --events-read) EVENTS_READ=$2 ;;
        *) echo "Unknown argument $1" >&2; exit 2 ;;
    esac
    shift 2
done
: "${STEP:?--step}" "${JOB:?--job}" "${RECIPE:?--recipe}" "${INPUT:?--input}" "${EVENTS:?--events}"

WORKDIR=$(pwd)
SCRIPTS=$(cd "$(dirname "$0")" && pwd)
# A relative file: input is relative to where the script was started.
case $INPUT in
    file:/*) ;;
    file:*) INPUT=file:$WORKDIR/${INPUT#file:} ;;
esac
# shellcheck source=/dev/null
source "$WORKDIR/$RECIPE"

AREA=$(mktemp -d)
cd "$AREA"
echo "$STEP of job $JOB: $RELEASE ($SCRAM_ARCH), global tag $GLOBAL_TAG"
echo "Input: $INPUT, lumis: ${LUMIS:-all}, events: $EVENTS"
# Where it ran: kept for diagnosing float-level differences.
echo "Host: $(hostname), CPU:$(grep -m1 'model name' /proc/cpuinfo | cut -d: -f2-), $(nproc) cores"

setup_release
scram b
eval "$(scramv1 runtime -sh)"
fetch_config

export RUNSTEP_STEP=$STEP RUNSTEP_JOB=$JOB RUNSTEP_INPUT=$INPUT RUNSTEP_EVENTS=$EVENTS \
    RUNSTEP_LUMIS=$LUMIS RUNSTEP_THREADS=$THREADS RUNSTEP_TIER_FILE=$AREA/output.tier
cat "$SCRIPTS/customise_step.py" >> "$CONFIG_FILE"
mkdir -p "$WORKDIR/cfg_files" "$WORKDIR/$OUT_DIR/metrics"
cp "$CONFIG_FILE" "$WORKDIR/cfg_files/${STEP}_config_${JOB}.py"

STATUS=0
CMSRUN_START=$(date +%s)
cmsRun "$CONFIG_FILE" > cmsRun.log 2>&1 || STATUS=$?
# Timing of the event loop, apart from setup and conditions loading: cmsRun's
# start and end, and when it began its first and last records.
{
    echo "cmsrun_start $CMSRUN_START"
    echo "cmsrun_end $(date +%s)"
    echo "records $(grep -c "Begin processing the" cmsRun.log)"
    echo "first_record $(grep -m1 "Begin processing the" cmsRun.log | sed 's/.* at //')"
    echo "last_record $(grep "Begin processing the" cmsRun.log | tail -1 | sed 's/.* at //')"
} > "$WORKDIR/$OUT_DIR/metrics/${STEP}_${JOB}.timing" || true
OUTPUT=${STEP}_output.root
# Old releases (CMSSW_4_2) report exceptions in another format and can leave
# an output file, so every check applies: no empty output may be used.
FAILURE=""
if [ ! -s "$OUTPUT" ]; then FAILURE="no output file was created"
elif grep -q "Begin Fatal Exception" cmsRun.log; then FAILURE="cmsRun hit a fatal exception"
elif [ "$STATUS" != "0" ]; then FAILURE="cmsRun exited with status $STATUS"
elif ! grep -q "Begin processing the 1st record" cmsRun.log; then FAILURE="cmsRun processed no events"
fi
if [ -n "$FAILURE" ]; then
    echo "[ERROR] $FAILURE; the cmsRun log:"
    cat cmsRun.log
    cd "$WORKDIR" && rm -rf "$AREA"
    exit 1
fi

stat -c%s "$OUTPUT" > "$WORKDIR/$OUT_DIR/metrics/${STEP}_${JOB}.size"
# The events read, from the log's "Begin processing the 7th record. Run 1, Event
# 2, LumiSection 3" lines. Only if it has every record (the config's
# MessageLogger can thin them out): otherwise no list is written.
if [ -n "$EVENTS_READ" ]; then
    rm -f "${WORKDIR:?}/${EVENTS_READ:?}"
    sed -n 's/.*Begin processing the \([0-9]*\)[a-z]* record\. Run \([0-9]*\), Event \([0-9]*\), LumiSection \([0-9]*\).*/\1 \2 \4 \3/p' \
        cmsRun.log > records.txt
    if awk '$1 != NR { bad = 1 } END { exit (bad || NR == 0) }' records.txt; then
        N_READ=$(wc -l < records.txt)
        if [ -n "${RUNSTEP_EVENTS_TO_PROCESS:-}" ]; then ENDED=selected
        elif [ "$EVENTS" -ge 0 ] && [ "$N_READ" -ge "$EVENTS" ]; then ENDED=limited
        else ENDED=all
        fi
        { echo "$ENDED"; cut -d' ' -f2- records.txt; } > "$WORKDIR/$EVENTS_READ"
    else
        echo "WARNING: the cmsRun log doesn't list every record: no list of the events read"
    fi
fi
OUTPUT_TIER=$(cat output.tier 2>/dev/null || true)
echo "${INPUT_TIER:-?} ${OUTPUT_TIER:-?}" > "$WORKDIR/$OUT_DIR/metrics/${STEP}_${JOB}.tier"
cp "$OUTPUT" "$WORKDIR/$OUT_DIR/${STEP}_${JOB}.root"
sync
cd "$WORKDIR"
rm -rf "$AREA"
echo "$STEP of job $JOB done: ${INPUT_TIER:-?} -> ${OUTPUT_TIER:-?}"
