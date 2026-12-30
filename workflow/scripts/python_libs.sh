# shellcheck shell=bash
# Sourced by the light rules: installs Python packages into a temporary
# directory (not the workspace, which HTCondor jobs are sent) and puts it on
# PYTHONPATH. Versions are fixed in python_constraints.txt.
#   source workflow/scripts/python_libs.sh uproot awkward ...
PYTHON_LIBS=$(mktemp -d)
pip install --quiet --no-cache-dir --break-system-packages --target "$PYTHON_LIBS" \
    --constraint workflow/scripts/python_constraints.txt "$@"
export PYTHONPATH=$PYTHON_LIBS${PYTHONPATH:+:$PYTHONPATH}
