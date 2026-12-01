import hashlib
import json
import re
import struct
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

import uproot

# Usage: reference_provenance.py <reference_urls.txt> <provenance.json> [max_files] [record_metadata.json]
#            [job_inputs.txt]
#
# The release, global tag and SCRAM arch each production step of the
# official reference was really made with, read from the reference files' own provenance (EDM
# files: AOD, RECO, MiniAOD). Open Data records can state a wrong recipe,
# e.g. /VBF1Parked/Run2012D-22Jan2013-v1/AOD says CMSSW_5_3_7_patch5 /
# FT_R_53_V18 while its files were made with CMSSW_5_3_7_patch6 / FT_R_53_V21.
#
#   MetaData/ProcessConfiguration (or ProcessHistory in newer files):
#                  process names and their releases
#   ParameterSets: each process's configuration, which references its
#                  GlobalTag ES source (PoolDBESSource@GlobalTag=+Q(<id>)),
#                  a separate entry holding globaltag=+S(<hex>), and its
#                  modules, whose FileInPath paths name the SCRAM arch
#
# Flat NanoAOD files have no provenance: then the files of the parent
# dataset the record links (its MiniAOD, which holds the RECO and PAT
# history) are read instead, given the record metadata.
#
# A reconstruction process (name containing RECO) whose release differs
# between the files, as when the prompt reco release changed with the run
# (2011 heavy ion: CMSSW_4_4_2_patch5, then patch7), gets the release in
# the process histories of the jobs' lumi sections (job_inputs.txt,
# plan_inputs.py) as "job_release". Merged files mix both releases, so the
# lumi sections are matched to their own histories.
#
# Writes {"processes": {"RECO": {"release": ..., "globaltag": ..., "scram_arch": ...,
#                                ["job_release": ..., "job_files": [...]]}, ...},
#         "files": [...], "notes": [...]}.
urls_file, out_json = sys.argv[1], sys.argv[2]
max_files = int(sys.argv[3]) if len(sys.argv) > 3 else 2
metadata_json = sys.argv[4] if len(sys.argv) > 4 else ""
job_inputs = sys.argv[5] if len(sys.argv) > 5 else ""


def hexstr(h):
    return bytes.fromhex(h.decode()).decode(errors="replace")


def name_release_pairs(raw):
    """(process name, release) pairs of streamed ProcessConfiguration or
    ProcessHistory data: names are short length-prefixed identifiers,
    releases quoted "CMSSW_..." strings, stored as a run of names followed
    by a run of releases in the same order."""
    rel = [(m.start(), m.end(), m.group(1).decode()) for m in re.finditer(rb'"(CMSSW_[0-9A-Za-z_]+)"', raw)]
    toks = [(a, "rel", r) for a, _, r in rel]
    i = 0
    while i < len(raw):
        n = raw[i]
        chunk = raw[i + 1:i + 1 + n]
        if (2 <= n <= 40 and len(chunk) == n and re.fullmatch(rb"[A-Za-z][A-Za-z0-9]*", chunk)
                and not any(a <= i < b for a, b, _ in rel)):
            toks.append((i, "name", chunk.decode()))
            i += 1 + n
        else:
            i += 1
    runs = []
    for _, kind, val in sorted(toks):
        if runs and runs[-1][0] == kind:
            runs[-1][1].append(val)
        else:
            runs.append((kind, [val]))
    pairs = []
    for (k1, names), (k2, releases) in zip(runs, runs[1:]):
        if k1 == "name" and k2 == "rel" and len(names) == len(releases):
            pairs += list(zip(names, releases))
    return pairs


# SCRAM architecture in the FileInPath parameters' resolved paths (e.g.
# ".../external/slc7_amd64_gcc820/data/..."). The same release can exist for
# several compilers, whose output differs at float-rounding level: the 2016
# UL RECO ran CMSSW_10_6_8_patch1 on slc7_amd64_gcc820, its MiniAOD on gcc700.
ARCH_PATTERN = re.compile(rb"/((?:slc|cc|el|cs)\d+_[a-z0-9]+_gcc\d+)/")


def new_process():
    return {"releases": set(), "globaltags": set(), "scram_archs": set()}


def processes_of(f):
    """{process name: {"releases", "globaltags", "scram_archs"}} of one EDM file."""
    md, ps = f["MetaData"], f["ParameterSets"]
    branch = "ProcessConfiguration" if "ProcessConfiguration" in md.keys() else "ProcessHistory"
    raw = b"".join(bytes(x) for x in md[branch].array(uproot.AsJagged(uproot.AsDtype("u1")), library="np"))
    procs = {}
    for name, rel in name_release_pairs(raw):
        procs.setdefault(name, new_process())["releases"].add(rel)

    entries = [bytes(x) for x in ps["IdToParameterSetsBlobs"].array(uproot.AsJagged(uproot.AsDtype("u1")), library="np")]
    # Each entry is a streamed pair<ParameterSetID, blob>: the 16-byte ID
    # (length byte 0x10) at offset 12.
    by_id = {e[13:29]: e for e in entries if len(e) > 29 and e[12] == 0x10}
    for e in entries:
        m = re.search(rb"@process_name=\+S\(([0-9A-F]+)\)", e)
        if not m:
            continue
        name = hexstr(m.group(1))
        refs = re.findall(rb"PoolDBESSource@GlobalTag=\+[PQ]\(([0-9a-f]{32})\)", e)
        for ref in refs:
            ident = bytes.fromhex(ref.decode())
            for g in entries:
                if ident in g:
                    for tag in re.findall(rb"globaltag=\+S\(([0-9A-F]+)\)", g):
                        procs.setdefault(name, new_process())["globaltags"].add(hexstr(tag))
        # The process's modules and ES modules are entries referenced by ID.
        for ref in set(re.findall(rb"=\+[PQ]\(([0-9a-f]{32})\)", e)):
            module = by_id.get(bytes.fromhex(ref.decode()), b"")
            for arch in ARCH_PATTERN.findall(module):
                procs.setdefault(name, new_process())["scram_archs"].add(arch.decode())
    return procs


# The processes the workflow reruns; others (HLT, LHC, Merge...) can
# legitimately differ between the runs in a file and aren't reported.
STEP_PROCESSES = ("RECO", "PAT", "NANO")

def has_provenance(f):
    return ("MetaData" in f and "ParameterSets" in f
            and {"ProcessConfiguration", "ProcessHistory"} & set(f["MetaData"].keys()))


def read_files(urls, result, merged):
    for url in urls:
        try:
            f = uproot.open(url, timeout=300)
            if not has_provenance(f):
                result["notes"].append("%s: no EDM provenance (e.g. flat NanoAOD)" % url)
                continue
            procs = processes_of(f)
        except Exception as e:
            result["notes"].append("%s: could not read provenance: %r" % (url, e))
            continue
        result["files"].append(url)
        for name, p in procs.items():
            m = merged.setdefault(name, new_process())
            for key in m:
                m[key] |= p[key]


def parent_files(metadata_json, n):
    """Files of the parent datasets the record links (e.g. a NanoAOD
    record's MiniAOD), which carry the provenance flat files lack."""
    meta = json.load(open(metadata_json))
    meta = meta.get("metadata", meta)
    urls = []
    for rel in meta.get("relations") or []:
        if not rel.get("recid"):
            continue
        with urllib.request.urlopen("https://opendata.cern.ch/api/records/%s" % rel["recid"], timeout=300) as resp:
            parent = json.load(resp)["metadata"]
        files = [f["uri"] for idx in parent.get("_file_indices") or [] for f in idx.get("files", [])]
        files += [f["uri"] for f in parent.get("files") or [] if f["uri"].endswith(".root")]
        urls += files[:n]
        print("Reading provenance from the parent dataset %s" % parent.get("title", rel["recid"]))
    return urls


def job_lumis(path):
    """(run, lumi) pairs of the jobs' lumi ranges ("<file>\t<run>:<a>-<run>:<b>,...")."""
    pairs = set()
    for line in open(path):
        ranges = line.rstrip("\n").split("\t", 1)[1] if "\t" in line else ""
        for item in filter(None, ranges.split(",")):
            ends = item.split("-")
            (r1, l1), (r2, l2) = [tuple(int(x) for x in e.split(":")) for e in (ends[0], ends[-1])]
            if r1 == r2:
                pairs.update((r1, l) for l in range(l1, l2 + 1))
    return pairs


def files_with_lumis(urls, pairs, wanted=3):
    """Reference files holding any of the (run, lumi) pairs, found from their
    LuminosityBlocks trees (a few kB each), stopping once `wanted` are found."""
    # LuminosityBlockAuxiliary stores its id as big-endian (run, lumi) uint32s.
    patterns = [struct.pack(">II", r, l) for r, l in sorted(pairs)]

    def scan(url):
        try:
            blobs = uproot.open(url, timeout=300)["LuminosityBlocks"]["LuminosityBlockAuxiliary"].array(
                uproot.AsJagged(uproot.AsDtype("u1")), library="np")
            data = b"".join(bytes(b) for b in blobs)
            return url if any(p in data for p in patterns) else None
        except Exception as e:
            print("%s: %r" % (url, e))
            return None

    found = []
    with ThreadPoolExecutor(16) as pool:
        for start in range(0, len(urls), 64):
            found += [u for u in pool.map(scan, urls[start:start + 64]) if u]
            if len(found) >= wanted:
                break
    return found[:wanted]


def string_vector(raw, i, n):
    """n length-prefixed strings of a streamed vector<string> starting at i."""
    if raw[i] != 0x40:
        raise ValueError("no vector at %d" % i)
    i += 6  # byte count and version
    out = []
    for _ in range(n):
        out.append(raw[i + 1:i + 1 + raw[i]].decode())
        i += 1 + raw[i]
    return out, i


# A history's streamed start: its length (uint32 < 10) and the names
# vector's header, then the first name.
HISTORY_START = re.compile(rb"\x00\x00\x00[\x01-\x09]@...\x00\t", re.DOTALL)


def process_histories(f):
    """{history ID: {process name: release}} of an EDM file. A history's ID is the MD5 of "<name> <pset id> <release> <pass id> "
    over its processes (edm::ProcessHistory::id() up to CMSSW 7)."""
    raw = b"".join(bytes(x) for x in f["MetaData"]["ProcessHistory"].array(
        uproot.AsJagged(uproot.AsDtype("u1")), library="np"))
    histories, i = {}, 0
    while True:
        m = HISTORY_START.search(raw, i)
        if not m:
            return histories
        n = raw[m.start() + 3]
        try:
            names, i = string_vector(raw, m.start() + 4, n)
            ids = []
            for _ in range(n):  # ParameterSetIDs: two object headers, then 16 bytes
                if raw[i + 10:i + 17] != b"@\x00\x00\x13\x00\t\x10":
                    raise ValueError("no ParameterSetID at %d" % i)
                ids.append(raw[i + 17:i + 33].hex())
                i += 33
            releases, i = string_vector(raw, i, n)
            passes, i = string_vector(raw, i, n)
        except (ValueError, IndexError):
            i = m.end()
            continue
        key = "".join("%s %s %s %s " % pc for pc in zip(names, ids, releases, passes))
        histories[hashlib.md5(key.encode()).hexdigest()] = {
            name: rel.strip('"') for name, rel in zip(names, releases)}


def lumi_histories(f):
    """{(run, lumi): history ID} from the LuminosityBlockAuxiliary entries:
    the history ID (a 16-byte string), then the LuminosityBlockID object
    (byte count 0x0e) holding big-endian run and lumi numbers."""
    out = {}
    for blob in f["LuminosityBlocks"]["LuminosityBlockAuxiliary"].array(
            uproot.AsJagged(uproot.AsDtype("u1")), library="np"):
        b = bytes(blob)
        k = b.find(b"\x00\t\x10")
        p = b.find(b"@\x00\x00\x0e", k + 19)
        if k >= 0 and p >= 0:
            out[struct.unpack(">II", b[p + 10:p + 18])] = b[k + 3:k + 19].hex()
    return out


def add_job_releases(result, all_urls, job_inputs):
    """job_release for reconstruction processes whose release differs between
    files: the release in the process histories of the jobs' own lumi sections.
    Merged files mix runs reconstructed with different releases, so whole
    files don't settle it."""
    mixed = [n for n, e in result["processes"].items() if "RECO" in n.upper() and len(e["all_releases"]) > 1]
    if not mixed:
        return
    pairs = job_lumis(job_inputs)
    if not pairs:
        result["notes"].append("%s: releases differ between files, and the jobs have no lumi ranges to pick one"
                               % ", ".join(mixed))
        return
    matched = files_with_lumis(all_urls, pairs)
    print("Files holding the jobs' lumi sections: %s" % (matched or "none"))
    found = {name: set() for name in mixed}
    files = set()
    for url in matched:
        try:
            f = uproot.open(url, timeout=300)
            histories = process_histories(f)
            for pair, hid in lumi_histories(f).items():
                if pair in pairs and hid in histories:
                    files.add(url)
                    for name in mixed:
                        if name in histories[hid]:
                            found[name].add(histories[hid][name])
        except Exception as e:
            result["notes"].append("%s: could not read the lumi sections' histories: %r" % (url, e))
    for name in mixed:
        releases = sorted(found[name])
        if len(releases) == 1:
            result["processes"][name]["job_release"] = releases[0]
            result["processes"][name]["job_files"] = sorted(files)
            print("%s: %s in the jobs' lumi sections" % (name, releases[0]))
        else:
            result["notes"].append("%s: the jobs' lumi sections don't settle one release (%s)"
                                   % (name, releases or "no lumi section history found"))


all_urls = [l.strip() for l in open(urls_file) if l.strip().endswith(".root")]
urls = all_urls[:max_files]
result = {"processes": {}, "files": [], "notes": []}
merged = {}
read_files(urls, result, merged)
if not result["files"] and metadata_json:
    read_files(parent_files(metadata_json, max_files), result, merged)

for name, m in merged.items():
    entry = {"release": "", "globaltag": "", "scram_arch": "", "all_releases": sorted(m["releases"]),
             "all_globaltags": sorted(m["globaltags"]), "all_scram_archs": sorted(m["scram_archs"])}
    # Use a value only when the files agree on one; otherwise leave it to the
    # record and say so (e.g. prompt reco whose release changed with the run).
    if len(m["releases"]) == 1:
        entry["release"] = next(iter(m["releases"]))
    elif m["releases"] and name in STEP_PROCESSES:
        result["notes"].append("%s: reference files disagree on the release: %s" % (name, sorted(m["releases"])))
    if len(m["globaltags"]) == 1:
        entry["globaltag"] = next(iter(m["globaltags"]))
    elif m["globaltags"] and name in STEP_PROCESSES:
        result["notes"].append("%s: reference files disagree on the global tag: %s" % (name, sorted(m["globaltags"])))
    if len(m["scram_archs"]) == 1:
        entry["scram_arch"] = next(iter(m["scram_archs"]))
    elif m["scram_archs"] and name in STEP_PROCESSES:
        result["notes"].append("%s: reference files disagree on the SCRAM arch: %s" % (name, sorted(m["scram_archs"])))
    result["processes"][name] = entry

if job_inputs and result["files"] and result["files"][0] in all_urls:
    add_job_releases(result, all_urls, job_inputs)

json.dump(result, open(out_json, "w"), indent=1)
for name, e in sorted(result["processes"].items()):
    if name not in STEP_PROCESSES and "RECO" not in name.upper():
        continue
    print("%-10s release %-30s global tag %-25s arch %s" % (name, e["release"] or e.get("job_release") or e["all_releases"],
                                                            e["globaltag"] or e["all_globaltags"],
                                                            e["scram_arch"] or e["all_scram_archs"]))
for n in result["notes"]:
    print("NOTE:", n)
