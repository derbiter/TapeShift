# Visual review

Open the HTML printed by `pilot` or `verify`. To rebuild an older report,
use `./tapeshift.sh review --open` for the default pilot or pass an audit
directory or `report.json` as described in the [pilot guide](PILOT.md).
This uses saved evidence only. Drives can remain offline.

## Work through the suggestions

1. Check the paths and Finder tags. Use **Copy path** to locate a recording
   in your editor or file manager. If the browser selects the path instead,
   copy it manually. A time or frame cue points to a place to start.
2. Compare the samples. Use the arrows for other saved frames, **Enlarge**
   for a larger view or **Highlight changes** for an approximate overlay.
   Orange marks strong differences in the second of two equal-sized JPEGs.
   Scaling and compression can hide or introduce changes. Always inspect the
   original frames at full resolution and listen to each audio track.
3. Choose **Agree**, **Disagree** or **Decide later**. **Undo** reverses a
   choice. Use the menu to revisit an item or review deferred items from the
   summary. **Flag A as a duplicate** means the files are byte-identical.
   **Flag A as covered** means B contains the checked picture and sound
   from A. Both choices record an opinion only. Decisions never
   change recordings, Finder tags or keeper recommendations.
4. Choose **Save review** before closing. The browser downloads a
   `TapeShift-review-*.json` containing absolute paths, reasons, suggestions
   and decisions. **Load review** restores choices only for the same report
   and matching list of suggestions. A new scan or a changed list needs a
   fresh review. The page also tries to save choices in this browser.
   Local storage may be disabled or unavailable on a new page.

The HTML embeds its script, styles and available pictures. No server or extra
libraries are needed. Without JavaScript you can read all suggestions and
expand the evidence, but interactive comparison and decision controls need it.
Keep reports, downloads and browser data private.

## Check the evidence

Use **See evidence** for a pair or open **Full report and technical evidence**
for the complete inventory. Search by path or issue and select a table header
to sort. The guide groups selected findings and may omit some comparisons.
A duplicate suggestion applies only to a verified, same-variant export.
Keep original captures, sidecars and independent backups.

On same-rate timelines, teal marks matching runs, gray unverified intervals
and orange estimated DV issue locations. Short events can be too small to
see. Use the numeric ranges. Frames start at zero and times are approximate.
For 2× comparisons, each step advances two frames on the faster side.

## Preview limits

A fresh scan selects up to six examples by default. Set `--previews N`
from 0 to 48 on `pilot` or `verify`. Zero omits new images. Add `--no-cache`
in a fresh audit to avoid persistent checkpoints. Previous reports and cached
images remain intact.

- Selection favors DV video or structural markers and short differences.
  Samples may show the first and last changed frames and neighbors around
  a two-frame change. Audio-only issues have no picture samples.
- DV positions and counterparts are estimates. Matching runs on both sides
  of an equal-length gap can suggest alignment. Unequal gaps do not support
  automatic frame pairing. Decoders can conceal damage.
- FFmpeg reads through the last requested frame once per clip, with a
  180-second limit per clip. Failed extraction leaves a preview unavailable.
  Preview availability and the overlay do not affect verification.
- Scan JSON contains no images. Keep `report.html` beside `report.json` so
  `review` can reuse matching embedded JPEGs. A missing or mismatched page,
  or one larger than 128 MiB, can leave a text-only review. Reopening never
  extracts new frames.
