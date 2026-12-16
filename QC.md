# Visual review

Open the HTML printed by `pilot` or `verify`. To rebuild an older report,
use `./tapeshift.sh review --open` for the default pilot or pass an audit
directory or `report.json` as described in the [pilot guide](PILOT.md).
This uses saved evidence only. Drives can remain offline.

## Originals to inspect

Open this panel first when it appears. The order suggests where to spend
your time. Only watching and listening can tell you how noticeable a problem
is. **Keep all captures and their sidecars.** Two captures can each preserve
something the other lost.

1. Expand an original and check its full path. Go to a listed time. Watch
   for freezes, listen for loops and check isolated audio markers with
   headphones. A timecode reset alone can be a recording boundary.
2. Choose **Compare originals first** or **Review pair** when available. Check
   a **Possible alternative** at **its own** time. Look for continuity
   before, during and after the affected section. **Both flagged** means
   the same type of marker occurs in both ranges. **Uncertain** calls for
   separate checks. An **Identical copy** carries the same recorded data.
   The player opens on a matching DV cue when available. If it starts
   elsewhere, inspect the listed positions in the full recordings.
3. Check the associated exports together. The panel groups exports with a
   single possible source and shows the evidence for each link. Several
   paths can share a file hash. Check length, full-track audio and the
   export's own warnings separately. Matching sound can include the same
   click. Re-exporting from the same capture can reproduce it.
   **Export checks** lists missing or possibly shortened exports separately.

Use **Download events CSV** for one row per measured range with the full
path. Keep the CSV private. Frame numbers start at zero. A label showing
frames 10–12 covers three frames. The exclusive end is 13. Overlapping
picture and audio events can refer to the same frames. TapeShift never
repairs or splices recordings.

## What am I deciding?

Each choice records how you want to follow up. Nothing is moved, deleted
or retagged. Check the full paths before choosing. **Copy path** gives
you the location to open in an editor. If the browser selects the text
instead, copy it manually.

| Finding | What to record |
| --- | --- |
| A and B are byte-identical exports | **Flag A as a duplicate** to identify A for later review, or **Keep both** if both paths matter. |
| Export B contains all checked picture and sound from A | **Flag A as covered** or **Keep both**. Metadata and editing projects may still depend on A. |
| Two clips overlap, differ or have uncertain coverage | **Keep both** or **Flag for inspection** to revisit a specific problem. |
| A single file needs checking | **Keep this file** or **Flag for inspection**. |

Use **Decide later** if you need more evidence. **Undo** reverses a choice.
Use the menu to revisit an item or **Review choices** to see your checklist.
Original captures are protected even if their bytes match. Choose **Keep both
originals** to close the item or **Flag for inspection** to follow up.

**Save review** downloads a private `TapeShift-review-*.json` with absolute
paths, reasons and decisions. Use **Load review** with the same scan and
questions. Keep older pages and saved decisions for reference. Earlier
Agree/Disagree votes cannot answer the new questions automatically. Browser
storage can be disabled or unavailable on a new page.

## Where should I look?

Open **Find differences in decoded frames** when available, or expand saved stills.
The difference view opens automatically for paired frames. A box on each
image points to a concentrated change. Compare the magnified crops of the
same area in A and B. The **Difference** image brightens pixel changes
by 8×, increasing to as much as 64× for very faint changes. The multiplier
applies to intensity. For widespread changes inspect the full frame.
Use **Hide differences** or **Show differences** to switch views.

Scaling, compression and imperfect alignment can create differences.
Matching previews cannot establish that the originals match. If a browser
blocks local pixel access or a change is hard to see, open both recordings
at the indicated positions and check the original frames and audio.

## Compare motion and sound

Add `--av-previews` to `pilot` or `verify` to prepare playback after analysis.
For an existing scan, use the [enrichment workflow](PILOT.md#add-playback-to-a-saved-pilot).
The scan and its decisions stay separate from the generated excerpts.

### Paired movies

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
4. For a short picture difference, open **Find differences in decoded frames**
   to check the original decoded positions and available neighbors.
   PNGs preserve RGB output from the decoder before playback scaling or
   deinterlacing. They are separate from the original pixel hashes.
   Inspect native YUV, fields and color in a suitable editor when needed.

### Listen to one original

A single original with a [DV audio marker](DV.md) can have a local WAV
excerpt. **Listen at** gives the original time and the offset into the
excerpt. Play through that moment. An AVI can store its first exposed
audio stream separately from its embedded DV blocks. A marker can be
present even when you hear no click.

Playback requires 16-bit integer PCM, one or two channels at 8–96 kHz,
reliable timing and matching encoded and decoded frame counts. TapeShift
preserves sample rate and channel order. With unlabeled channels, confirm
their assignment in your editor. Uncertain timing or missing samples can
leave only a frame cue. Check the original for other audio streams.

### Why is a preview missing?

Expand **Playback**. The excerpt count includes all the clips you can
play. The paired and audio-only counts tell you how many items have those
previews. One pair may have several excerpts. Choose an item number to
inspect a gap. The omitted count only covers known omissions. An older
cache may record what was saved without recording what was planned.

- **Identical bytes.** Compare the SHA-256 and full paths. No movie is needed.
- **No reliable alignment.** Unequal gaps or uncertain timing can prevent
  synchronized playback. Inspect the indicated moments separately.
- **One recording.** Only eligible DV audio warnings get standalone sound.
  Other single-file checks can use stills or timing notes.
- **No playback saved.** Offline reopening only reuses existing assets.
  Connect the drive and [add playback](PILOT.md#add-playback-to-a-saved-pilot).
  Check the new item number first if you have an older report.
- **Limit or render error.** Check the notice for that item. Retry a smaller
  selection with `--item N` or adjust the byte limit as needed. A failed
  sample never changes the verification result.

A **Shared footage** sample shows aligned context. Check outside that window
for unmatched material. **Sound tail** directs attention to the end of an
audio track. A missing sample, silence or a similar-looking movie cannot
prove that any file is redundant.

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
- The A/B renderer supports up to four mono or stereo streams per side with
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

Playback uses a **96 MiB budget per page**. Set `--av-max-mib N` to choose
1–512 MiB on a new scan, an enrichment or an offline rebuild. Repeat a
larger budget when rebuilding offline. The queue gives each eligible item
a turn before adding extra windows, up to six per item. It stops when
the next whole excerpt won't fit. There is no default page-wide count limit.

| Operation | Default | With `--previews N` |
| --- | --- | --- |
| New scan, stills only | 6 still groups | 0–48 groups |
| New scan with `--av-previews` | 24 still groups and playback within budget | Up to N excerpts and up to N still groups, capped at 48 groups |
| Rebuild with `review` | Reuse available stills and include playback within budget | Positive N limits playback only. Zero omits stills and playback. |

Use `--previews 0` to omit previews. Earlier reports and assets stay in
place. Reserve extra space for HTML, indexes, the scan cache and temporary
files. A movie must fit under 12 MiB. A render uses one worker, a 180-second
extraction timeout and 30-second mux and probe timeouts. A failure leaves
the scan evidence available.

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

The HTML embeds its script, styles and available JPEGs. Optional MP4,
PNG and WAV files are adjacent assets. Without JavaScript you can read all
suggestions and expand the evidence. Interactive controls need JavaScript.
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

Add `--no-cache` in a fresh audit to avoid persistent checkpoints.
Previous reports and cached images remain intact.

- Selection favors DV video or structural markers and short differences.
  Samples may show the first and last changed frames and neighbors around
  a two-frame change. Audio-only issues have no JPEG samples.
- DV positions and counterparts are estimates. Matching runs on both sides
  of an equal-length gap can suggest alignment. Unequal gaps do not support
  automatic frame pairing. Decoders can conceal damage.
- FFmpeg reads through the last requested frame once per clip, with a
  180-second limit per clip. Failed extraction leaves a preview unavailable.
  Preview availability and the difference view do not affect verification.
- Scan JSON contains no images. Keep `report.html` beside `report.json` so
  `review` can reuse matching embedded JPEGs. A missing or mismatched page,
  or one larger than 128 MiB, can leave a text-only review. Offline reopening
  never extracts new frames.
