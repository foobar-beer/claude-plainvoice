"""Measure the instruments on the author's own labeled material.

Section 1 reads what was recorded at capture time and is never recomputed.
Sections 2 to 4 rerun the check now. Only held-out items count as evidence
that a detector generalizes; dev items were available while tuning.

The check is corpus-aware, so every measurement here leaves the measured
text out of the habit profile. A corpus file is judged by the habits of the
other corpus files. A pair's own side never vouches for itself.
"""

import hashlib
import json
import random
from pathlib import Path

from .bound import run_read
from .check import check_with_voice, display_excerpt
from .detect import metric_sentences
from .segment import normalize_ws, segment
from .voice import (NO_LABEL, ISOLATION_ARTIFACTS, PvError, context_findings, isolated_findings, para_at,
                    primary_label, read_utf8)

LOW_N = 30
LOW_NOTE = ("Low confidence. There are fewer than %d items here, so one more item can move these rates by "
            "several points. Treat them as a sketch." % LOW_N)


def _pct(a, b):
    return "%d of %d (%.0f%%)" % (a, b, 100.0 * a / b) if b else "0 of 0"


def _item_text(it):
    return it.get("machine") if it["_kind"] == "pair" else it.get("text")


def is_retrospective(cap):
    """A capture computed at import time rather than when the author flagged the line."""
    return bool(cap.get("retrospective")) or cap.get("mode") == "import"


def prospective(items, retrospective=False):
    """Capture rows by label, for true prospective captures or, with retrospective=True, import-time ones."""
    rows = {}
    for it in items:
        cap = it.get("capture") or {}
        if is_retrospective(cap) != retrospective:
            continue
        for key in ("(all)", primary_label(it)):
            r = rows.setdefault(key, {"n": 0, "caught": 0, "caught_beyond_short": 0, "audited": 0,
                                      "escaped": 0, "first": None, "last": None})
            r["n"] += 1
            r["caught"] += 1 if cap.get("check_caught") else 0
            r["caught_beyond_short"] += 1 if set(cap.get("check_codes") or []) - {"R-SHORT"} else 0
            r["audited"] += 1 if cap.get("audit_seen") else 0
            r["escaped"] += 1 if cap.get("audit_seen") and not cap.get("audit_caught") else 0
            d = (cap.get("at") or it.get("date") or "")[:10]
            if d:
                r["first"] = min(r["first"] or d, d)
                r["last"] = max(r["last"] or d, d)
    return rows


def _recall(items, store):
    rows = {}
    detail = []
    for it in items:
        text = _item_text(it)
        habits = store.habit_profile(leave_out=text)
        iso = isolated_findings(text, store, habits=habits)
        any_c = bool(iso)
        beyond = any(f["code"] != "R-SHORT" for f in iso)
        bw = any(f["severity"] in ("block", "warn") for f in iso)
        ctx = None
        draft = it.get("draft")
        if draft and Path(draft).is_file():
            hits, _ = context_findings(read_utf8(draft), text, store, habits=habits)
            if hits is not None:
                ctx = bool(hits)
        detail.append({"id": it["id"], "label": primary_label(it), "caught": any_c, "caught_beyond_short": beyond,
                       "caught_block_warn": bw,
                       "in_context": ctx, "codes": sorted({f["code"] for f in iso})})
        for key in ("(all)", primary_label(it)):
            r = rows.setdefault(key, {"n": 0, "any": 0, "beyond": 0, "bw": 0, "ctx_n": 0, "ctx": 0})
            r["n"] += 1
            r["any"] += any_c
            r["beyond"] += beyond
            r["bw"] += bw
            if ctx is not None:
                r["ctx_n"] += 1
                r["ctx"] += ctx
    codes = {}
    for d in detail:
        for c in d["codes"]:
            codes[c] = codes.get(c, 0) + 1
    return {"rows": rows, "items": detail, "codes": codes}


def false_alarms(store):
    """Check the confirmed corpus one paragraph at a time against the rest of it.

    A finding in a paragraph is judged by the habits of the whole corpus
    minus that paragraph, which keeps the other paragraphs of the same file.
    A rate measured over the whole piece (triples, rather than) is judged by
    the corpus without the file, since the piece is what is measured. Every
    block and warn is listed, since each one is either a detector fault or a
    habit the calibration has to record.
    """
    blocks, warns, cands, words = [], [], 0, 0
    raw_warns = raw_blocks = 0
    files = 0
    for e, text in store.corpus_texts():
        files += 1
        seen = {}
        # The judge runs inside the check's own read, so segmenting here is under the same limit.
        docs = []

        def judge(h, name=e["file"], text=text, seen=seen, docs=docs):
            if not docs:
                docs.append(segment(text))
            pid = para_at(docs[0], h.start)
            if pid not in seen:
                seen[pid] = store.habit_profile(leave_para=(name, pid))
            return seen[pid]
        res = check_with_voice(text, store, habits=store.habit_profile(leave_out=e["file"]), habits_for=judge)
        raw = check_with_voice(text, store, habits=False)
        raw_warns += sum(1 for f in raw.findings if f["severity"] == "warn")
        raw_blocks += sum(1 for f in raw.findings if f["severity"] == "block")
        words += res.doc.word_count() if res.doc is not None else 0
        for f in res.findings:
            row = {"file": e["file"], "line": f["line"], "code": f["code"], "excerpt": f["excerpt"],
                   "message": f["message"]}
            if f["severity"] == "block":
                blocks.append(row)
            elif f["severity"] == "warn":
                warns.append(row)
            else:
                cands += 1
    per = (lambda n: round(n * 1000.0 / words, 2) if words else None)
    return {"files": files, "words": words, "blocks": blocks, "warns": warns, "candidates": cands,
            "warns_before_habits": raw_warns, "blocks_before_habits": raw_blocks,
            "warns_per_1000": per(len(warns)), "candidates_per_1000": per(cands)}


def _side(text, store, habits, label):
    fs = isolated_findings(text, store, habits=habits)
    words = max(run_read(label, segment, text).word_count(), 1)
    bw = sum(1 for f in fs if f["severity"] in ("block", "warn"))
    cand = len(fs) - bw
    return {"words": words, "block_warn": bw, "candidates": cand,
            "bw_per_100": round(bw * 100.0 / words, 2), "cand_per_100": round(cand * 100.0 / words, 2)}


def pair_direction(store, pairs):
    """Compare the two sides of each pair by block and warn findings per 100 words.

    A rate, since raw counts punish whichever side is longer. Candidates are
    reported per 100 words beside it and do not decide the direction.
    """
    out = []
    for p in pairs:
        habits = store.habit_profile(leave_out=p["own"])
        m = _side(p["machine"], store, habits, "the machine side of pair %s" % p["id"])
        o = _side(p["own"], store, habits, "the own side of pair %s" % p["id"])
        diff = round(m["bw_per_100"] - o["bw_per_100"], 2)
        out.append({"id": p["id"], "machine": m, "own": o, "diff": diff,
                    "cand_diff": round(m["cand_per_100"] - o["cand_per_100"], 2)})
    return {"pairs": out, "basis": "block and warn findings per 100 words",
            "machine_worse": sum(1 for x in out if x["diff"] > 0),
            "tie": sum(1 for x in out if x["diff"] == 0), "own_worse": sum(1 for x in out if x["diff"] < 0)}


def report(store):
    if not store.is_v2():
        raise PvError("no plainvoice 2 voice at %s" % store.path)
    items = store.items()
    pairs = [i for i in items if i["_kind"] == "pair"]
    held = [i for i in items if i.get("split") == "heldout"]
    dev = [i for i in items if i.get("split") == "dev"]
    corpus_sentences = sum(len(metric_sentences(run_read("corpus file %s" % e["file"], segment, t)))
                           for e, t in store.corpus_texts())
    labels = {}
    for i in items:
        labels.setdefault(primary_label(i), {"heldout": 0, "dev": 0})[i.get("split", "dev")] += 1
    return {
        "schema": "plainvoice.eval.v1",
        "voice": str(store.path),
        "isolation_excluded": sorted(ISOLATION_ARTIFACTS),
        "prospective": prospective(items),
        "retrospective": prospective(items, retrospective=True),
        "audit_data": any((i.get("capture") or {}).get("audit_seen") for i in items),
        "heldout": _recall(held, store),
        "dev": _recall(dev, store),
        "false_alarms": false_alarms(store),
        "pair_direction": pair_direction(store, pairs),
        "sizes": {"items": len(items), "flags": len(items) - len(pairs), "pairs": len(pairs),
                  "heldout": len(held), "dev": len(dev), "labels": labels,
                  "corpus_files": len(store.eligible_corpus()), "corpus_sentences": corpus_sentences},
        "warnings": store.habit_notes(),
    }


def _label_order(rows):
    return ["(all)"] + sorted(k for k in rows if k != "(all)")


def render(rep):
    L = []
    L.append("plainvoice eval for %s" % rep["voice"])
    for w in rep.get("warnings") or []:
        L.append("warning: %s" % w)
    L.append("")
    L.append("1. Prospective capture (recorded when the author flagged each line, never recomputed)")
    L.append("   the headline is the catch beyond R-SHORT; any code includes a short-line hit that proves little")
    for title, rows in (("prospective", rep["prospective"]),
                        ("retrospective (computed at import)", rep.get("retrospective") or {})):
        if not rows:
            L.append("   %s: no items" % title)
            continue
        L.append("   %s:" % title)
        for k in _label_order(rows):
            r = rows[k]
            L.append("   %-20s caught beyond R-SHORT %s; any code %d; %s to %s"
                     % (k, _pct(r["caught_beyond_short"], r["n"]), r["caught"], r["first"] or "-",
                        r["last"] or "-"))
    if not rep.get("audit_data"):
        L.append("   no audit data yet")
    else:
        for title, rows in (("prospective", rep["prospective"]),
                            ("retrospective", rep.get("retrospective") or {})):
            r = rows.get("(all)")
            if r:
                L.append("   %s items audited %d, escaped an audit %d" % (title, r["audited"], r["escaped"]))
    L.append("")
    L.append("2. Held-out now (pv check today on each held-out flag and pair machine side)")
    L.append("   each line is checked on its own; %s is left out because it only fires on a line"
             " standing alone" % ", ".join(rep["isolation_excluded"]))
    L.append("   the figures run from strict to loose, starting with block or warn, then any code beyond R-SHORT,"
             " then any severity")
    L.append("   flagged lines are often fragments, so R-SHORT on a fragment proves nothing")
    for title, sec in (("held-out", rep["heldout"]), ("dev", rep["dev"])):
        if title == "dev":
            L.append("   dev items (seen while tuning, not evidence that the detectors generalize):")
        rows = sec["rows"]
        if not rows:
            L.append("   %s: no items" % title)
            continue
        for k in _label_order(rows):
            r = rows[k]
            ctx = ("; in context %s" % _pct(r["ctx"], r["ctx_n"])) if r["ctx_n"] else ""
            L.append("   %-20s recall block or warn %s; beyond R-SHORT %s; any severity %s%s"
                     % (k, _pct(r["bw"], r["n"]), _pct(r["beyond"], r["n"]), _pct(r["any"], r["n"]), ctx))
        if sec["codes"]:
            L.append("   caught by: " + ", ".join("%s %d" % (c, n) for c, n in
                                                  sorted(sec["codes"].items(), key=lambda x: (-x[1], x[0]))))
        missed = [d["id"] for d in sec["items"] if not d["caught"]]
        if missed:
            L.append("   missed: " + ", ".join(missed))
    L.append("")
    fa = rep["false_alarms"]
    L.append("3. False alarms (pv check over the confirmed corpus, %d files, %d words)" % (fa["files"], fa["words"]))
    L.append("   each paragraph is judged by the habits of the rest of the corpus, its own file included")
    L.append("   each block or warn below is a detector fault or a habit the calibration must record")
    for title, rows, extra in (("block findings", fa["blocks"], " (should be 0; %d before habits)"
                                % fa.get("blocks_before_habits", 0)),
                               ("warns", fa["warns"], " (%s per 1000 words; %d before habits)"
                                % (fa["warns_per_1000"], fa.get("warns_before_habits", 0)))):
        L.append("   %s: %d%s" % (title, len(rows), extra))
        for b in rows:
            ex, more = display_excerpt(b["excerpt"])
            L.append('     %s L%d %s "%s"%s' % (b["file"], b["line"], b["code"], ex, "..." if more else ""))
    L.append("   candidates: %d (%s per 1000 words)" % (fa["candidates"], fa["candidates_per_1000"]))
    L.append("")
    pdir = rep["pair_direction"]
    L.append("4. Pair direction (block and warn findings per 100 words, machine side against own side)")
    L.append("   a rate, since raw counts punish the longer side; candidates are shown apart and decide nothing")
    L.append("   machine side worse in %s; tie %d; own side worse %d"
             % (_pct(pdir["machine_worse"], len(pdir["pairs"])), pdir["tie"], pdir["own_worse"]))
    for p in pdir["pairs"]:
        m, o = p["machine"], p["own"]
        L.append("     %s block or warn per 100 words, machine %.2f (%d in %d words) against own %.2f (%d in %d"
                 " words), difference %+.2f" % (p["id"], m["bw_per_100"], m["block_warn"], m["words"],
                                        o["bw_per_100"], o["block_warn"], o["words"], p["diff"]))
        L.append("       candidates per 100 words, machine %.2f against own %.2f" % (m["cand_per_100"],
                                                                                o["cand_per_100"]))
    L.append("")
    sz = rep["sizes"]
    L.append("5. Sample sizes")
    L.append("   %d items (%d flags, %d pairs), %d held-out, %d dev; corpus %d files, %d sentences"
             % (sz["items"], sz["flags"], sz["pairs"], sz["heldout"], sz["dev"], sz["corpus_files"],
                sz["corpus_sentences"]))
    for lab in sorted(sz["labels"]):
        c = sz["labels"][lab]
        L.append("   %-20s held-out %d, dev %d" % (lab, c["heldout"], c["dev"]))
    if min(sz["items"], sz["heldout"]) < LOW_N:
        L.append("   " + LOW_NOTE)
    L.append("")
    L.append("These numbers describe the instruments. The author's read decides the voice.")
    return "\n".join(L)


def _corpus_runs(store):
    """Runs of one to four consecutive sentences inside one corpus paragraph."""
    runs = []
    for e, text in store.corpus_texts():
        doc = run_read("corpus file %s" % e["file"], segment, text)
        for b in doc.blocks:
            if b.kind not in ("paragraph", "list-item", "blockquote"):
                continue
            us = [u for u in b.units if u.kind in ("sentence", "list-item", "blockquote", "code-lead-in")]
            for i in range(len(us)):
                for k in range(1, 5):
                    if i + k > len(us):
                        break
                    part = us[i:i + k]
                    runs.append({"file": e["file"], "line": part[0].line, "ids": [(e["file"], u.n) for u in part],
                                 "sentences": k, "words": sum(u.words for u in part),
                                 "text": " ".join(u.text for u in part)})
    return runs


def reader_doc(store, seed=1729, fill=None):
    """Build a blind document with held-out lines planted among corpus passages.

    Corpus filler is shaped like the planted items so length gives nothing
    away. Each filler copies the shape of a planted item chosen at random. It
    is one of the three corpus runs nearest that shape, by sentence count and
    then by words. A corpus sentence is used at most once.
    """
    items = [i for i in store.items() if i.get("split") == "heldout"]
    planted = []
    for i in items:
        text = normalize_ws(_item_text(i))
        doc = run_read("held-out item %s" % i["id"], segment, text)
        planted.append({"kind": "planted", "ref": i["id"], "label": primary_label(i), "text": text,
                        "sentences": max(1, len(doc.units)), "words": doc.word_count()})
    if not planted:
        raise PvError("no held-out items to plant")
    runs = _corpus_runs(store)
    rng = random.Random(seed)
    want = fill if fill is not None else max(3 * len(planted), LOW_N)
    used = set()
    chosen = []
    for _ in range(want):
        template = rng.choice(planted)
        free = [r for r in runs if not used.intersection(r["ids"])]
        if not free:
            break
        # Rank by sentence count first and word count second.
        near = sorted(free, key=lambda r: (abs(r["sentences"] - template["sentences"]),
                                           abs(r["words"] - template["words"])))
        pick = rng.choice(near[:3])
        used.update(pick["ids"])
        chosen.append({"kind": "corpus", "ref": "corpus:%s#L%d" % (pick["file"], pick["line"]), "label": None,
                       "text": pick["text"], "sentences": pick["sentences"], "words": pick["words"]})
    allitems = planted + chosen
    rng.shuffle(allitems)
    lines = []
    key_items = []
    for k, it in enumerate(allitems):
        line = 2 * k + 1
        lines.append(it["text"])
        key_items.append({"line": line, "end_line": line, "kind": it["kind"], "ref": it["ref"],
                          "label": it["label"]})
    doc = "\n\n".join(lines) + "\n"

    def mean(xs):
        return round(sum(xs) / len(xs), 1) if xs else None
    key = {"schema": "plainvoice.readerkey.v1", "seed": seed,
           "doc_sha256": hashlib.sha256(doc.encode("utf-8")).hexdigest(),
           "planted": len(planted), "corpus": len(chosen), "items": key_items,
           "shape": {"planted_mean_words": mean([p["words"] for p in planted]),
                     "corpus_mean_words": mean([c["words"] for c in chosen]),
                     "planted_mean_sentences": mean([p["sentences"] for p in planted]),
                     "corpus_mean_sentences": mean([c["sentences"] for c in chosen])}}
    return doc, key


def _key_problem(key):
    """Why key is not a reader key as reader_doc writes one, or None."""
    if not isinstance(key, dict):
        return "the key is not a JSON object"
    for f in ("planted", "corpus"):
        if not isinstance(key.get(f), int) or isinstance(key.get(f), bool):
            return "the key has no whole number under %r" % f
    if not isinstance(key.get("items"), list):
        return "the key has no list under 'items'"
    for n, it in enumerate(key["items"]):
        where = "item %d of the key" % n
        if not isinstance(it, dict):
            return "%s is not a JSON object" % where
        if it.get("kind") not in ("planted", "corpus"):
            return "%s has kind %s, not planted or corpus" % (where, json.dumps(it.get("kind"))[:40])
        for f in ("line", "end_line"):
            if not isinstance(it.get(f), int) or isinstance(it.get(f), bool) or it[f] < 1:
                return "%s has no line number under %r" % (where, f)
        if it["end_line"] < it["line"]:
            return "%s ends before it starts" % where
        if it["kind"] == "planted" and not isinstance(it.get("label"), (str, type(None))):
            return "%s has a label that is not text" % where
    return None


def score_reader(key, artifact):
    """Score a reader artifact against a key from reader_doc. A key or artifact of another shape is a PvError."""
    problem = _key_problem(key)
    if problem:
        raise PvError("%s; give the key file pv eval reader-doc wrote" % problem)
    if not isinstance(artifact, dict) or not isinstance(artifact.get("findings", []), (list, type(None))):
        raise PvError("the artifact is not a JSON object with a list under 'findings'")
    findings = artifact.get("findings") or []
    flagged_lines = set()
    for f in findings:
        if isinstance(f, dict) and isinstance(f.get("line"), int):
            a = f["line"]
            b = f.get("end_line") if isinstance(f.get("end_line"), int) else a
            flagged_lines.update(range(a, b + 1))
    hits = {"planted": 0, "corpus": 0}
    per_label = {}
    item_lines = set()
    for it in key["items"]:
        span = set(range(it["line"], it["end_line"] + 1))
        item_lines |= span
        hit = bool(span & flagged_lines)
        hits[it["kind"]] += hit
        if it["kind"] == "planted":
            r = per_label.setdefault(it.get("label") or NO_LABEL, [0, 0])
            r[0] += hit
            r[1] += 1
    stray = sorted(flagged_lines - item_lines)
    sha_note = None
    if artifact.get("draft_sha256") and artifact["draft_sha256"] != key.get("doc_sha256"):
        sha_note = "artifact draft_sha256 does not match the reader document"
    return {"planted": key["planted"], "planted_found": hits["planted"], "corpus": key["corpus"],
            "corpus_flagged": hits["corpus"], "per_label": per_label, "stray_lines": stray,
            "sha_mismatch": sha_note}


def render_score(s):
    L = ["Reader score on the blind document",
         "   recall on planted lines: %s" % _pct(s["planted_found"], s["planted"]),
         "   false positives on corpus sentences: %s" % _pct(s["corpus_flagged"], s["corpus"])]
    for lab in sorted(s["per_label"]):
        a, b = s["per_label"][lab]
        L.append("   %-20s %s" % (lab, _pct(a, b)))
    if s["stray_lines"]:
        L.append("   findings on lines that hold no item: %s" % ", ".join(map(str, s["stray_lines"])))
    if s["sha_mismatch"]:
        L.append("   warning: " + s["sha_mismatch"])
    if s["planted"] < LOW_N:
        L.append("   " + LOW_NOTE)
    return "\n".join(L)


def dumps(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False)
