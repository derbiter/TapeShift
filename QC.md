# Visual review

Open the HTML printed by `pilot` or `verify`. To rebuild an older report,
use `./tapeshift.sh review --open` for the default pilot or pass an audit
directory or `report.json` as described in the [pilot guide](PILOT.md).
This uses saved evidence only. Drives can remain offline.

## Compare motion and sound

Add `--av-previews` to `pilot` or `verify` to prepare playback after analysis.
For an existing scan, use the [enrichment workflow](PILOT.md#add-playback-to-a-saved-pilot).
The scan and its decisions stay separate from the generated excerpts.

1. Check the suggestion, evidence and full paths. Play starts from the
   lead-in even when the page opens paused on the first issue. Click a
   picture or press Space to pause. Drag the timeline, use the left and
   right arrows to step, or slow playback to half or quarter speed.
2. Select A or B to switch sound at the current position. **Play A then B**
   replays the same window twice at normal speed. Sound requires a gesture.
   Use the track menu for additional streams. **Waves** shows peak levels
   on one scale, A above B and left above right for stereo.
3. Use the segment buttons to visit other excerpts. The playhead covers
   only the loaded movie. Expand **Full recordings and detected intervals**
   to see the data in context. Gray means uncertain coverage, teal shows
   aligned runs, orange highlights differences or warnings and a blue
   outline marks the sampled windows. **See evidence** includes the
   numeric ranges, even for sections without a movie.
4. For a short picture difference, open **Inspect exact decoded frames**
   to check the original decoded positions and available neighbors.
   PNGs preserve RGB output from the decoder before playback scaling or
   deinterlacing. They are separate from the original pixel hashes.
   Inspect native YUV, fields and color in a suitable editor when needed.

Byte-identical pairs display the SHA-256 and both paths. They require no
playback. A missing sample, silence or a similar-looking movie cannot prove
that any file is redundant.

### Coverage and timing

- Up to six seconds of change are shown with two seconds of context on
  each available side. At a boundary TapeShift uses available footage.
  `--context 4` requests four seconds instead. Choose 2–5 seconds.
  `--item N` restricts generation to a numbered review item. Repeat it to
  include more items. The review queue itself stays intact.
- Longer events use onset, midpoint and recovery windows. Overlapping
  windows on one alignment can merge. For a freeze from 10 to 40 seconds,
  the windows 8–12, 23–27 and 38–42 cover 8 affected seconds and 4 seconds
  of context. The other 22 affected seconds remain unshown. Totals use
  interval unions within the selected event.
- A/B pictures share one H.264 clock. Each listening choice uses a separate
  MP4 with that same encoded picture and a single AAC stream. Indexed,
  constant-rate ProRes can use bounded seeks checked against picture and
  audio timestamps. Other inputs use decoded ordinals. Interlaced material
  with known order uses one BWDIF picture per source frame. The player
  fits the display aspect into each half of the screen.
- Timelines use zero-based frames, exclusive end positions and nominal
  rates. DV markers are estimates. Clock resets, unequal gaps, cadence
  problems and mixed rates can prevent a trustworthy comparison. TapeShift
  withholds unsafe pairings. Inspect the full evidence and originals.
- The renderer supports up to four mono or stereo streams per side with
  known timing and channel layout. It keeps relative levels, channel order,
  native sample rates and track offsets. It never pads short audio.
  Unsupported layouts, missing timing and early ends are called out.
  Verify all tracks separately, including any omitted streams.
- Orange sound ranges initially represent approximate scan blocks. Where
  native PCM is comparable, the player reports the first and last differing
  samples in the excerpt. Material in between can match. AAC encoder delay,
  browser seeking, compression and decoder concealment limit playback
  precision. Use original PCM for forensic judgments.

### Storage and recovery

`--previews N` defaults to six and applies separately to still groups and
movie excerpts. New scans allow up to 48 still groups and cap movies at 24.
Saved-scan enrichment accepts 0–24. Zero disables new rendering. The queue
visits each eligible pair before allocating extra windows. `--av-max-mib N`
limits distinct referenced media per page to 1–512 MiB, default 96. Reserve
extra space for HTML, indexes, the scan cache and temporary files. A movie
must fit under 12 MiB. A render uses one worker, a 180-second extraction
timeout and 30-second mux and probe timeouts. A failure leaves the scan
evidence available.

Keep the private `tapeshift-av/` folder next to its HTML. Asset names are
opaque content hashes. Moving just the HTML breaks playback. Keep other
reports private too. Each new review can add assets to the folder. The
per-page limit does not limit cumulative disk usage. Cached renders depend
on input hashes, stream details, aligned ranges, renderer and FFmpeg
versions. Repeat an interrupted enrichment to reuse complete files.
`--no-cache` creates a separate `av-*` playback directory for a new render
and skips reusable playback records. Reopen that HTML directly.

Missing or damaged assets can leave only stills and text on an offline
rebuild. Preserve earlier output and choose a fresh private directory with
`--output` when regenerating damaged assets. Creating movies requires
FFmpeg with libx264 and AAC. Use a local browser that supports H.264/AAC.
No server or network connection is required.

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

The HTML embeds its script, styles and available JPEGs. The optional MP4
and PNG files are adjacent assets. Without JavaScript you can read all suggestions and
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

## Saved JPEG limits

A fresh scan selects up to six examples by default. Set `--previews N`
from 0 to 48 on `pilot` or `verify`. Zero omits new images. Add `--no-cache`
in a fresh audit to avoid persistent checkpoints. Previous reports and cached
images remain intact.

- Selection favors DV video or structural markers and short differences.
  Samples may show the first and last changed frames and neighbors around
  a two-frame change. Audio-only issues have no JPEG samples.
- DV positions and counterparts are estimates. Matching runs on both sides
  of an equal-length gap can suggest alignment. Unequal gaps do not support
  automatic frame pairing. Decoders can conceal damage.
- FFmpeg reads through the last requested frame once per clip, with a
  180-second limit per clip. Failed extraction leaves a preview unavailable.
  Preview availability and the overlay do not affect verification.
- Scan JSON contains no images. Keep `report.html` beside `report.json` so
  `review` can reuse matching embedded JPEGs. A missing or mismatched page,
  or one larger than 128 MiB, can leave a text-only review. Offline reopening
  never extracts new frames.
