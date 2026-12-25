"""Deterministic, rerunnable ingest of a prepared video folder into the TCRMP 3D registry.

Run `atlasprep.md`'s procedure first so the folder holds exactly one standard-
named video per site/transect/date (`TCRMP{YYYYMMDD}_3D_{SITE}_{T#}.{ext}`; see
`prep_tools.py`). `ingest_folder()` then, for every file in the folder: skips
anything that does not parse as a TCRMP 3D video name, skips a parsed name that
still carries a part suffix (merge it first), otherwise runs `ffprobe` for size,
duration, container, and codec, derives the readable id and season token from
the name, and creates or updates the matching registry row. Rerunning on an
unchanged folder produces no new events; rerunning after an operator edit
(season token, readable id, process, or notes) leaves that edit alone. Ingest
IS the authority on where a video currently sits, though: every run does a
second, unprotected update of `video_location` / `video_location_verified` to
the folder just ingested, so a rerun after the folder moves picks up the new
location even for an existing row.

A row whose readable id the operator corrected in the atlas after an earlier
ingest is found again on the next run by its `original_videos` file name (at
the same site and transect) rather than by the id recomputed from that name,
so re-ingesting a folder never resurrects the old id as a second row for the
same recording. On that path the identity cells (site, transect, year, season
token) are left as the operator set them; only the ffprobe facts and the
location are refreshed.

Non-video files sitting in the folder (`prep_log.csv`, `atlasprep.md`, stray
`.txt`/`.log` notes) are ignored outright; anything else whose name does not
parse is only reported as a skipped/unparsed file if `ffprobe` confirms it is
actually a video (so junk files with a video-like extension are ignored too,
not listed as noise). A file whose name DOES parse but is corrupted or
truncated (ffprobe fails to open it) is reported skipped with the ffprobe
error and does not stop the rest of the folder from ingesting.

A driver turn names its own rows with `--only-ids` (Python: `only_ids=`). Then
only a video whose registry row carries one of those readable ids is created or
updated; a video of any other row is left alone: it is not probed, its row
gains no event, it does not count as a skipped recording, and it is named on a
`LEFT ALONE:` line. The row a video belongs to is found as above (by the id its
name gives, else by `original_videos` after a rename), and the id that row
carries now is the one checked against the list. Under `--only-ids` a file name
holding a control or separator character (a newline in its extension still
parses) is not ingested. A call without `--only-ids`, which every turn made
before the list existed sends, ingests every video in the folder as it always
has. Every name and reason printed has its unprintable characters escaped, so a
file name can never forge a line of the driver log.

CLI: `python3 atlasingest.py <folder> [--dry-run | --apply] [--only-ids ID,ID,...]`.
`--apply` writes, which is also what a call without `--dry-run` does.
"""
import argparse
import json
import os
import subprocess
import sys

sys.path.insert(0, os.environ.get("VICARIUS_ROOT", "/mnt/rip/vicarius_drive/vicarius") + "/_METADATA/3d")
import naming3d
import registry

REVIEW_INSTRUCTION = (
    "Open the atlas (module tile TCRMP 3D atlas) and REVIEW each new row: check the readable id and "
    "season token, edit in place if the survey season is wrong, uncheck process for lit/unlit "
    "duplicates and bad takes."
)

# Extensions that never hold video, so they never need an ffprobe round trip
# to rule out: prep_log.csv, atlasprep.md, and any stray text notes sitting
# in the season folder are ignored before we even try to parse their name.
NON_VIDEO_EXTENSIONS = {".csv", ".txt", ".md", ".log"}
# Exit code when a video file in the folder was not ingested. A skipped file is
# a recording that did not reach the registry, and until 2026-09-08 this script
# exited zero however many it skipped, so the Carousel, which reads the exit
# code and nothing else, recorded the season as ingested.
EXIT_SKIPPED = 2
# Result status of a video whose registry row is not one of the rows a turn
# listed with --only-ids, and the prefix of the line that names it. Such a file
# is another row's business, so it neither stops the season nor counts as a
# recording the registry is missing.
STATUS_LEFT_ALONE = "left_alone"
LEFT_ALONE_PREFIX = "LEFT ALONE: "
NOT_INGESTED_PREFIX = "NOT INGESTED: "
ONLY_IDS_SEPARATOR = ","
ID_FORM = "SITE_T#_YYYYann or SITE_T#_YYYY_pbl"


def probe(path):
    """Run ffprobe on `path`, returning {"size_gb", "duration_s", "container", "codec"}."""
    out = subprocess.run(
        ["ffprobe", "-v", "error",
         "-show_entries", "format=size,duration,format_name",
         "-show_entries", "stream=codec_name,codec_type",
         "-of", "json", path],
        check=True, capture_output=True, text=True,
    )
    data = json.loads(out.stdout)
    fmt = data.get("format") or {}
    video_streams = [s for s in (data.get("streams") or []) if s.get("codec_type") == "video"]
    if not video_streams:
        raise RuntimeError(f"ffprobe found no video stream in {path}")
    container = (fmt.get("format_name") or "").split(",")[0]
    codec = video_streams[0].get("codec_name", "")
    size_gb = round(int(fmt.get("size", 0)) / 1e9, 3)
    duration_s = round(float(fmt.get("duration", 0.0)), 1)
    return {"size_gb": size_gb, "duration_s": duration_s, "container": container, "codec": codec}


# ffprobe reports "N/A" for size or duration on some containers, so probe()'s
# int()/float() calls raise a plain ValueError. json.JSONDecodeError is a
# ValueError subclass, so catching the parent covers both, and one odd file
# never aborts the rest of the folder.
PROBE_ERRORS = (subprocess.CalledProcessError, RuntimeError, ValueError)


def _looks_like_video(path):
    """True if `ffprobe` can open `path` and finds at least one video stream."""
    try:
        probe(path)
    except PROBE_ERRORS:
        return False
    return True


def _short_error(exc):
    """One short line describing a probe() failure, for a skip reason."""
    if isinstance(exc, subprocess.CalledProcessError):
        stderr = (exc.stderr or "").strip()
        if stderr:
            return stderr.splitlines()[-1][:200]
    return str(exc)[:200]


def _row_for_video(name, site, transect):
    """The registry row already ingested from video `name` at `site`/`transect`,
    or None. Matched on original_videos, which no rename touches, so a row
    whose readable id the operator corrected is found again rather than
    duplicated."""
    for row in registry.load():
        if (row.get("original_videos") or "").strip() != name:
            continue
        if (row.get("site") or "").upper() != site.upper():
            continue
        if (row.get("transect") or "").upper() != transect.upper():
            continue
        return row
    return None


def parse_only_ids(text):
    """Read the comma list of readable ids given to --only-ids.

    Parameters:
        text: the flag's value, e.g. "TEST_T1_2023ann,TEST_T1_2024_pbl". Spaces
            around an entry are dropped; a repeated id counts once.

    Returns:
        A frozenset of readable ids.

    Raises:
        ValueError: when the list is empty, holds an empty entry, or an entry
            that is not a readable id; the message names it.

    Example:
        parse_only_ids(" TEST_T1_2023ann ,TEST_T1_2023ann") -> frozenset({"TEST_T1_2023ann"})
    """
    if not isinstance(text, str):
        raise TypeError(f"--only-ids takes a comma list of readable ids as text, got {type(text).__name__}")
    entries = [entry.strip() for entry in text.split(ONLY_IDS_SEPARATOR)]
    if any(entry == "" for entry in entries):
        raise ValueError(f"--only-ids {text!r} holds an empty entry; give the turn's readable ids "
                         f"separated by single commas, so nothing was written")
    return normalise_only_ids(entries)


def normalise_only_ids(only_ids):
    """Check a turn's list of readable ids and return it as a frozenset.

    Parameters:
        only_ids: an iterable of readable ids ("MRS_T1_2023ann"). A bare string is
            refused, because it would read as one id per character.

    Returns:
        A frozenset of the ids, repeats dropped.

    Raises:
        TypeError: when `only_ids` is a string, is not iterable, or holds a non-string.
        ValueError: when it is empty or an entry is not a readable id; the message names it.
    """
    if isinstance(only_ids, (str, bytes)):
        raise TypeError(f"only_ids must be a list of readable ids, not the bare string {only_ids!r}")
    try:
        items = list(only_ids)
    except TypeError as exc:
        raise TypeError(f"only_ids must be a list of readable ids, got {type(only_ids).__name__}") from exc
    if not items:
        raise ValueError("only_ids names no row, so this turn would ingest nothing; nothing was written")
    for item in items:
        if not isinstance(item, str):
            raise TypeError(f"each id in only_ids must be a string, got {type(item).__name__}")
        if not naming3d.ID_PATTERN.match(item):
            raise ValueError(f"only_ids entry {item!r} is not a readable id of the form {ID_FORM}; "
                             f"nothing was written")
    return frozenset(items)


def _resolve_row(name, parsed, name_rid):
    """The registry row video `name` belongs to: (row or None, the id it carries, renamed row or None).

    The row is the one with the id the file name gives (`name_rid`); failing
    that, a row ingested from this same file and renamed since (see
    _row_for_video); failing both, none, and the id is `name_rid`."""
    existing = registry.get(name_rid)
    if existing is not None:
        return existing, name_rid, None
    renamed = _row_for_video(name, parsed["site"], parsed["transect"])
    if renamed is not None:
        return renamed, renamed["readable_id"], renamed
    return None, name_rid, None


def _left_alone(name, rid):
    """The result for a video whose row `rid` is not one of the turn's rows."""
    return {"file": name, "readable_id": rid, "status": STATUS_LEFT_ALONE,
            "reason": f"row {rid} is not one of this turn's rows (--only-ids); its registry row was not touched"}


def _write_row(folder, name, parsed, facts, existing, rid, renamed, actor, dry_run):
    """Create or update row `rid` from video `name` and its ffprobe `facts`; returns the result dict."""
    status = "updated" if existing is not None else "created"
    fields = {
        "original_videos": name,
        "video_size_gb": facts["size_gb"],
        "video_duration_s": facts["duration_s"],
        "video_format": f"{facts['container']}/{facts['codec']}",
    }
    if renamed is None:
        # Identity from the file name. Skipped for a row reached through a
        # rename: that row's identity is what the operator corrected it to,
        # and year is not an operator-protected column, so writing it back
        # would undo half of the rename.
        fields.update({
            "site": parsed["site"],
            "transect": parsed["transect"],
            "year": parsed["date"][:4],
            "season_token": naming3d.season_token(parsed["date"]),
        })
    if existing is None:
        fields["ingested_at"] = registry.now()

    if not dry_run:
        # Identity + ffprobe facts: protect operator-edited cells (season
        # token, readable id, process, notes) if this row already exists.
        registry.upsert(rid, fields, actor, protect_operator=True)
        # Location is not operator-owned: ingest is the authority on
        # where the video currently sits, so this always overwrites it.
        registry.upsert(rid, {"video_location": folder, "video_location_verified": registry.now()},
                         actor, protect_operator=False)

    reason = "" if renamed is None else "matched an existing row renamed after an earlier ingest"
    return {"file": name, "readable_id": rid, "status": status, "reason": reason}


def _ingest_parsed(folder, name, parsed, actor, dry_run, only_ids):
    """Ingest one video whose name parsed; returns its result dict.

    Without `only_ids` the steps are the ones this script has always taken:
    part check, probe, then the row lookup and the write. With `only_ids` the
    row is looked up first, so a video of another row is left alone before it
    is probed, and a hostile file name of a listed row is refused."""
    name_rid = naming3d.readable_id(parsed["site"], parsed["transect"], parsed["date"])
    rid = name_rid
    resolved = None
    if only_ids is not None:
        resolved = _resolve_row(name, parsed, name_rid)
        rid = resolved[1]
        if rid not in only_ids:
            return _left_alone(name, rid)
        if not name.isprintable():
            return {"file": name, "readable_id": rid, "status": "skipped",
                    "reason": "the file name holds a control or separator character; rename it and run again"}
    if parsed["part"] is not None:
        return {"file": name, "readable_id": rid, "status": "skipped",
                "reason": "merge parts first (see atlasprep.md)"}
    try:
        facts = probe(os.path.join(folder, name))
    except PROBE_ERRORS as exc:
        return {"file": name, "readable_id": rid, "status": "skipped",
                "reason": f"ffprobe failed: {_short_error(exc)}"}
    if resolved is None:
        # The review step the spec asks for includes renaming a row whose
        # season was derived wrong, and a rename moves the key, so the row is
        # also looked for by the video file it was ingested from.
        resolved = _resolve_row(name, parsed, name_rid)
    existing, rid, renamed = resolved
    return _write_row(folder, name, parsed, facts, existing, rid, renamed, actor, dry_run)


def ingest_folder(folder, actor="ingest", dry_run=False, only_ids=None):
    """Ingest every video in `folder` into the registry.

    Parameters:
        folder: the prepared season folder.
        actor: the name every registry event is signed with.
        dry_run: True computes and reports everything but never writes to the registry.
        only_ids: None (every video), or the readable ids of one turn's rows: only
            those rows are created or updated, and a video of any other row gets
            status "left_alone" (see normalise_only_ids for what is refused).

    Returns:
        One result dict per file: {"file", "readable_id", "status"
        ("created"|"updated"|"skipped"|"left_alone"), "reason"}.

    Raises:
        TypeError, ValueError: from normalise_only_ids, before anything is read or written.
    """
    if only_ids is not None:
        only_ids = normalise_only_ids(only_ids)
    folder = os.path.abspath(folder)
    results = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue

        ext = os.path.splitext(name)[1].lower()
        if ext in NON_VIDEO_EXTENSIONS:
            continue

        parsed = naming3d.parse_video_name(name)
        if parsed is None:
            if not _looks_like_video(path):
                continue
            results.append({"file": name, "readable_id": None, "status": "skipped",
                             "reason": "name does not match TCRMP{YYYYMMDD}_3D_{SITE}_{T#}"})
            continue
        results.append(_ingest_parsed(folder, name, parsed, actor, dry_run, only_ids))

    return results


def printable(text):
    """`text` with every unprintable character written as its escape (a newline as \\n).

    A file name can hold a newline; printed raw it would start a line of its own
    in the driver log, which reads lines by their prefix."""
    return "".join(ch if ch.isprintable() else ch.encode("unicode_escape").decode("ascii") for ch in text)


def left_alone_lines(results):
    """One LEFT ALONE line per video of another row, in folder order."""
    return [f"{LEFT_ALONE_PREFIX}{printable(r['file'])} ({printable(r['reason'])})"
            for r in results if r["status"] == STATUS_LEFT_ALONE]


def exit_status(results):
    """EXIT_SKIPPED when a video in the folder was not ingested, else 0; a left-alone video does not count."""
    return EXIT_SKIPPED if any(r["status"] == "skipped" for r in results) else 0


def _print_table(results):
    """Print one line per result under a header, names and reasons escaped by printable()."""
    if not results:
        print("No files found.")
        return
    header = ("file", "readable_id", "status", "reason")
    rows = [header] + [(printable(r["file"]), r["readable_id"] or "-", r["status"], printable(r["reason"]))
                       for r in results]
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    for i, row in enumerate(rows):
        print("  ".join(cell.ljust(widths[j]) for j, cell in enumerate(row)))
        if i == 0:
            print("  ".join("-" * widths[j] for j in range(len(header))))


def report(results, folder):
    """Print the results table, the review instruction, every left-alone video and every skipped one.

    Each skipped video gets one NOT INGESTED line and each left-alone video one
    LEFT ALONE line; the driver log picks the first kind out by its prefix."""
    _print_table(results)
    print()
    print(REVIEW_INSTRUCTION)

    left_alone = left_alone_lines(results)
    if left_alone:
        print()
        for line in left_alone:
            print(line)
        print(f"{len(left_alone)} video file(s) in {printable(folder)} belong to rows outside this turn "
              f"and were left as they are.")

    skipped = [r for r in results if r["status"] == "skipped"]
    if skipped:
        print()
        for r in skipped:
            print(f"{NOT_INGESTED_PREFIX}{printable(r['file'])} ({printable(r['reason'])})")
        print(f"{len(skipped)} video file(s) in {printable(folder)} were not ingested and are in no "
              f"registry row. Each one is a recording this folder holds and the registry does "
              f"not know about.")


def _only_ids_arg(text):
    """argparse type for --only-ids: parse_only_ids, its refusal shown as a usage error."""
    try:
        return parse_only_ids(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def main():
    """Parse the command line, ingest the folder, print the report, exit EXIT_SKIPPED when a video was not ingested."""
    parser = argparse.ArgumentParser(
        description="Deterministic, rerunnable ingest of a prepared video folder into the TCRMP 3D registry.")
    parser.add_argument("folder", help="Prepared season folder of standard-named videos, e.g. 2024_annual")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true",
                      help="Compute and report what would happen without writing to the registry")
    mode.add_argument("--apply", action="store_true",
                      help="Write to the registry; a call without --dry-run writes too")
    parser.add_argument("--only-ids", type=_only_ids_arg, default=None, metavar="ID,ID,...",
                        help="Readable ids of one turn's rows, comma separated: only these rows are created "
                             "or updated, and a video of any other row is left alone and listed")
    args = parser.parse_args()

    if args.dry_run:
        print("DRY RUN: nothing will be written to the registry.\n")

    results = ingest_folder(args.folder, actor="ingest", dry_run=args.dry_run, only_ids=args.only_ids)
    report(results, args.folder)
    status = exit_status(results)
    if status:
        sys.exit(status)


if __name__ == "__main__":
    main()
