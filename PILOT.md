# Private archive pilots

Verification reads its selected roots and writes only to a separate audit.
It never creates source sidecars, reorganizes recordings or changes tags.
Use a stable read-only mount where possible. The OS may update access times.
Image failing media before a sustained scan.

## Run and resume

```bash
audit="$HOME/LocalReview"
./tapeshift.sh pilot --source "/Volumes/Capture/Card A" \
  --derivative "/Volumes/Exports/Batch 1" --finder-tags \
  --expect deinterlaced --expect proxy --output "$audit" --preflight
```

1. Review inventory and storage estimates on stderr. Repeat without
   `--preflight` to scan and create the audit directory. Use `--jobs 1` for
   slow mounts. The displayed ETA estimates remaining files from the average
   so far. Large clips, comparison and preview time can dominate.
2. Open the printed HTML report to [review the findings](QC.md). Store
   reports, decisions, thumbnails, cache and temporary PCM in a private
   location. Reports and exported decisions include absolute paths.
3. Add `--resume` to repeat with the same roots and output. To compare against
   the initial report, also pass `--compare-report "$audit/report.json"`.
   Read the new report path from stdout. Prior reports remain in place.

Repeat either folder option as needed. To narrow a scan, repeat
`--media-extension avi` or `--media-extension dv` for the desired video types.
IDX and DAT are still inventoried. With `--compare-report`, historical file
and all-track PCM matches are listed separately. Old paths are never opened.
An audio match can include silence and does not establish video identity.
Changing the extension selection also changes the scope.

Use positional folders for mixed trees or `--choose` for a macOS folder
picker. TapeShift treats AVI and DV files as originals by default. Use
`--source` for folders of originals in other formats and `--derivative` only
for export folders. Explicit roles override automatic detection. A nested
role overrides a broader selection. Only the selected directories are traversed,
even if the displayed common path is much broader. Roots cannot be symlinks.
Nested links and irregular media files are skipped. Missing or inaccessible
roots stop preflight. A changed or skipped inventory suppresses candidates.

On macOS the optional default pilot output is
`~/Library/Application Support/TapeShift/reports/pilot`. Linux uses
`$XDG_DATA_HOME/TapeShift/reports/pilot` or the equivalent under
`~/.local/share`. Set `--output` for a different local workspace. Choose a
new directory for each independent selection. A matching cache verifies
the selected roots on resume. The CLI never guesses a replacement drive.

## Reopen a pilot with the archive disconnected

Use `./tapeshift.sh review --open` for the default pilot. For the custom
audit above, choose the latest scan or select a specific one.

```bash
./tapeshift.sh review "$audit" --open
./tapeshift.sh review "$audit/report.json" --output "$audit/first-review.html"
```

TapeShift looks for schema 3 or 4 `report.json` in the audit directory
and its immediate `run-*` folders, newest modification time first. Check
the selected path in the terminal. Unreadable or incompatible reports can
be skipped. Use only trusted reports.
A saved scan may still have gaps in coverage. Keep everything if the report
indicates an incomplete scan.

Review writes a new `review-*.html` beside the selected JSON unless you
request a new HTML filename in an existing directory outside the archive.
On macOS, `--open` launches the page. Otherwise open the printed path.
The page uses the original scan evidence with the current review rules.
If playback was saved with a larger budget, pass that budget again, for
example `./tapeshift.sh review --av-max-mib 256 --open` for the default
pilot. Reopening can only show previously saved excerpts.
An older page can have different item numbers and choices. Keep that page
and your earlier decisions. Reopen the latest review and confirm both
paths before using `--item N`. Use `--resume` on the pilot command with
storage connected to check current files and Finder tags again.

## Add playback to a saved pilot

To create short excerpts from mounted recordings, pass a trusted schema 3
or 4 report and the specific folders you want to authorize. The scan may
contain other folders. Only selected regular files inside the approved
roots can supply media. Use direct paths without symlinks.

```bash
./tapeshift.sh review "$audit/report.json" --av-previews \
  --media-root "/Volumes/Capture/Card A" --media-root "/Volumes/Exports/Batch 1" \
  --open
```

For the default pilot on macOS, use the folder picker and allow up to
256 MiB of playback. Repeat `--choose` to authorize more folders.

```bash
./tapeshift.sh review --av-previews --choose --av-max-mib 256 --open
```

This is how to generate excerpts omitted by an older page's 24-excerpt
limit. Playback now defaults to 96 MiB per page with no page-wide count
limit. Use `--previews N` only if you also want a count limit. See
[playback limits](QC.md#storage-and-recovery) for the separate still limits.

To focus on one suggestion, use its number in the current review for the
same JSON. Authorize both recordings in a pair, or the original alone
for a single-file audio check.

```bash
./tapeshift.sh review "$audit/report.json" --av-previews \
  --media-root "/Volumes/Capture/Card A" --item 3 --context 4 --open
```

Run the same enrichment again after interruption. TapeShift recomputes
the SHA-256 of each selected recording, then checks the cached assets.
A changed file, ambiguous path, broken link or absent volume may prevent
playback. An enrichment with no usable excerpts returns status 1 and
still prints the new evidence page if the inputs and output are valid.
Check individual warnings even when some excerpts succeed.
If an older review had a different queue, run the playback command above
once with the drive connected. TapeShift can reuse compatible excerpts
after checking the recordings. Future offline reviews match each excerpt
to its saved scan, source paths and, for movies, A/B order.

For new scans, append `--av-previews` to the pilot command without
`--preflight`. The JSON is saved before optional playback rendering.
After an interruption, use that JSON with `review` to finish enrichment
or repeat the full pilot with `--resume`. Only a new scan refreshes
Finder tags, inventory and keeper evidence or adds [DV measurements](DV.md)
missing from an older report. A scanner change can require fresh decoding.

Keep the page and its adjacent playback directory together. Leave
`report.json` and `report.html` in the audit for future offline rebuilds.
`review --open` checks saved playback digests in the page destination.
If you choose another destination, copy the playback directory there
first or expect a stills-only page. Store these files on private local
storage and keep them out of shared folders and source control.

## Space and recovery

The pilot estimates PCM at four bytes per sample per channel, using the
longer reported track or container duration. At 48 kHz stereo that is
1.38 GB per hour. It adds a 25% PCM margin, 32 kB per second of known
duration and a 2 GiB reserve. An unknown duration budgets at least 1 GiB
or the input size for PCM. These are estimates. Compressed inputs, inaccurate
headers and concurrent writes can exceed them. Cached scans also check space
because new comparisons may need PCM. Watch free space, keep reports private,
and use smaller selections if required.

On interruption, reconnect the same storage and repeat with `--resume`.
Completed rows survive normal interrupts. Invalid cache checksums force
reanalysis. If SQLite itself is damaged, keep that audit for investigation
and run a fresh scan with another output. Do not reuse untrusted caches.
Use the same approach after changing scope. A prior report can identify
matching content at another path or absence at a previous path within
the same complete scope. Absence elsewhere does not prove loss.

## Finder review

`--finder-tags` reads macOS user-tag plists and legacy FinderInfo **after**
analysis. Numeric red (6) means suspected discard and yellow (5) means
suspected keeper. Localized or custom text alone never assigns meaning.
Both colors produce a conflict. Inaccessible or malformed metadata stays
unresolved. SMB and external filesystems can omit attributes. An untagged
result only describes the attributes visible on this mount.

Review red recordings without full verified coverage first, then yellow
recordings with errors. Even red-tagged originals are protected. Among
identical exports, path order can break a tie. This says nothing about
health. The selected copy may differ from your tagged choice. Tags never enter
fingerprints, pair scoring or keeper selection. A resume reads them again.

Exit 0 means a report was produced without skipped paths. Inspect individual
issues even on success. Exit 1 indicates incomplete scan coverage, 2 indicates
a setup or operational error, and 130 indicates an interrupted scan.
