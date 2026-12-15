
# --- Appended by cmsrun_step.sh: sets the job's input, events and output. ---
# Python 2.6 compatible (CMSSW 4_2). Values come from the environment.
import os as _os

_step = _os.environ["RUNSTEP_STEP"]
process.source.fileNames = cms.untracked.vstring(_os.environ["RUNSTEP_INPUT"])
process.maxEvents = cms.untracked.PSet(input=cms.untracked.int32(int(_os.environ["RUNSTEP_EVENTS"])))

# Only where the config has a thread setting (not in e.g. CMSSW_5_3 configs).
if _os.environ.get("RUNSTEP_THREADS") and hasattr(getattr(process, "options", None), "numberOfThreads"):
    process.options.numberOfThreads = cms.untracked.uint32(int(_os.environ["RUNSTEP_THREADS"]))
    process.options.numberOfStreams = cms.untracked.uint32(0)

if _os.environ.get("RUNSTEP_LUMIS"):
    process.source.lumisToProcess = cms.untracked.VLuminosityBlockRange(*_os.environ["RUNSTEP_LUMIS"].split(","))

# events_to_process (debugging): only these "run:event" events or ranges.
if _os.environ.get("RUNSTEP_EVENTS_TO_PROCESS"):
    process.source.eventsToProcess = cms.untracked.VEventRange(*_os.environ["RUNSTEP_EVENTS_TO_PROCESS"].split(","))

if hasattr(process, "RandomNumberGeneratorService"):
    for _param in process.RandomNumberGeneratorService.parameterNames_():
        _module = getattr(process.RandomNumberGeneratorService, _param)
        if hasattr(_module, "initialSeed"):
            _module.initialSeed = cms.untracked.uint32(12345 + int(_os.environ["RUNSTEP_JOB"]))

# CMSSW_3_x / 4_2 / 4_4 / 5_3: lumiProducer reads a luminosity DB schema that
# no longer exists; it only fills lumi-level products that aren't compared.
# (5_3: Tier-0 prompt reco configs, RunPromptReco.py --scenario pp, have it.)
if _os.environ.get("CMSSW_VERSION", "").startswith(("CMSSW_3_", "CMSSW_4_2_", "CMSSW_4_4_", "CMSSW_5_3_")) \
        and hasattr(process, "lumiProducer"):
    # Sequences first, so paths only hold direct references; itervalues():
    # values() of 4_2's SortedKeysDict is broken.
    for _container in list(process.sequences_().itervalues()) + list(process.paths_().itervalues()):
        while _container.remove(process.lumiProducer):
            pass
    del process.lumiProducer
    print("Removed lumiProducer (luminosity DB unavailable for this release)")

_output = "file:%s_output.root" % _step
if _step == "nano":
    # Flat NanoAOD, written next to the config's EDM output.
    _existing = list(process.outputModules.values())[0]
    process.NANOAODoutput = cms.OutputModule("NanoAODOutputModule",
        fileName=cms.untracked.string(_output),
        outputCommands=_existing.outputCommands,
        compressionLevel=cms.untracked.int32(9),
        compressionAlgorithm=cms.untracked.string("LZMA"),
    )
    process.NANOAODoutput_step = cms.EndPath(process.NANOAODoutput)
    process.schedule.append(process.NANOAODoutput_step)
else:
    # Outputs with SelectEvents are skims, unless there is nothing else (the
    # 2011 heavy-ion rereco writes only events passing its centrality filter).
    _candidates = ([m for m in process.outputModules.values() if not hasattr(m, "SelectEvents")]
                   or list(process.outputModules.values()))
    _main = None
    # AOD before MINIAOD: taking MINIAOD causes ProductNotFound.
    for _tier in ["AOD", "MINIAOD"]:
        for _m in _candidates:
            if hasattr(_m, "dataset") and hasattr(_m.dataset, "dataTier") and _m.dataset.dataTier.value() == _tier:
                _main = _m
                break
        if _main is not None:
            break
    if _main is None:
        _non_dqm = [m for m in _candidates if m.type_() != "DQMRootOutputModule"]
        _main = _non_dqm and _non_dqm[0] or _candidates[0]
    _main.fileName = cms.untracked.string(_output)

# The kept output's data format, for the logs and metrics (cmsrun_step.sh).
if _os.environ.get("RUNSTEP_TIER_FILE"):
    if _step == "nano":
        _out_tier = "NANOAOD"
    elif hasattr(_main, "dataset") and hasattr(_main.dataset, "dataTier"):
        _out_tier = _main.dataset.dataTier.value() or "?"
    else:
        _out_tier = "?"
    _f = open(_os.environ["RUNSTEP_TIER_FILE"], "w")
    _f.write(_out_tier + "\n")
    _f.close()
