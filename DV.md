# Reviewing DV capture errors

TapeShift checks the encoded DV25 data in addition to decoding video and
comparing PCM. A deck can substitute part of the preceding picture before
the file reaches the computer. The resulting pixels may decode cleanly.
The encoded STA field can still identify the affected video blocks.

The check runs for 720×480 and 720×576 DV25 with 4:1:1 or 4:2:0 sampling.
It reads raw `.dv` directly. For AVI and other containers, FFmpeg copies
the first DV video stream to a pipe. This adds a sequential read without
another video decode or an extracted media file.

## How to read the findings

The DV section lists zero-based frame positions in the encoded stream.
Inspect the same moment in both captures. Corrupt or missing frames may
shift the decoded picture relative to that position. Counts cover the
frames examined. Detailed events stop at 100 per clip. Compact, end-exclusive
ranges continue for each event type. A mismatch between encoded and decoded
counts makes direct frame mapping unsafe.

| Finding | What to review |
| --- | --- |
| `video_sta` | Nonzero video block status. Hex A can mean a previous-frame replacement, C a next-frame replacement, E unspecified concealment and F an error. The count beside each code is the number of flagged blocks in that frame. |
| `audio_errors` | Entire embedded DV audio blocks filled with the reserved invalid sample code, based on the AAUX audio format. Listen to the corresponding section of both copies. |
| `ambiguous_aaux` | Conflicting or unsupported embedded audio format codes. |
| `dif_structure` | Unexpected sequence, section, block number or PAL/NTSC flag. Payload checks skip this frame because its block positions are uncertain. |
| `timecode_break` | A jump or reset in observed SD DV timecode. Recording boundaries and midnight rollover can be legitimate. |
| `incomplete` or `unsupported` | A short frame, unreadable stream or unsupported DV profile prevented a complete check. Keep the file for review. |

Some AVI files carry separate PCM and lack embedded audio source packs.
TapeShift reports that gap and checks the exposed audio tracks in the
regular verifier. Individual bad audio samples, timecode breaks, unmarked
concealment and errors introduced before DV recording can escape detection.
Transcoded ProRes cannot supply the original DV status bits. Keep originals
and compare independent captures when defects matter.

## Repeated pictures and audio

New scans can check whether consecutive identical decoded pictures also
carry identical, nonconstant embedded audio payloads. Inspect these sections
for a freeze or loop. Regular motion patterns or periodic sound can repeat
naturally. An AVI's separately stored PCM can differ from the embedded sound.

In the scan JSON, `events.repeated_av_frames` records zero-based,
end-exclusive ranges. The initial picture is excluded from the repeated
count. This check requires supported 16-bit linear DV audio and reliable
frame mapping. Missing or ambiguous format data, error-filled audio blocks,
constant audio, irregular cadence and frame count mismatches limit coverage.

For supported 16-bit audio, `dv.invalid_samples_by_channel` and
`dv.counts.invalid_audio_samples` describe affected sample values in fully
marked embedded audio blocks. The mapping excludes padding. These counts
cannot establish the loudness of a click or the condition of a separate
audio track.

Reopening older HTML or rebuilding it with `review` cannot add these
measurements. Repeat [the scan](VERIFY.md#resume-or-repeat-a-scan) with
the original recordings connected. Existing reports remain available.

## Sony HVR-MRC1

[Sony's operating instructions, page 18](https://pro.sony/s3/cms-static-content/operation-manual/3290149121.pdf#page=18)
describe camera and clip numbers, a date and time, unset clocks, IDX and
Tracks.dat, and automatic division at 4 GB. Number reuse, a zero date and
a large AVI do not establish damage, ordering or duplication.

For an observed INDXV200 pattern only, the scanner tests a 16-byte header
and count against 16-byte entries. A DT prefix may encode six date/time
bytes. The trailing big-endian integer may match a decoded frame count.
These are empirical correlations, without a published field specification.
Cross-check the separate clock and count flags. Multiple recordings can
match entries in one index. Same-stem matches, duplicate timestamps and
candidate split boundaries are advisory. Preserve unmatched indexes and DAT.
TapeShift never joins or repairs segments.

The timecode check samples the first valid pack in standard and legacy
subcode positions following [FFmpeg's DV demuxer](https://ffmpeg.org/doxygen/trunk/libavformat_2dv_8c_source.html).
It handles NTSC drop-frame numbering. Missing packs break continuity, and
copies within a frame can disagree. DVRescue offers complementary
frame-level reports, including concealment and per-sequence statistics.
Run it independently against a working copy when available. TapeShift
does not invoke it or require an installation.

## Technical references

- [DVRescue frame and block error definitions](https://mipops.github.io/dvrescue/sections/dvrescue_documents.html#sta)
- [MediaArea DV Analyzer audio error examples](https://mediaarea.net/DVAnalyzer/audio-errors)
- [FFmpeg DV block layout](https://ffmpeg.org/doxygen/trunk/libavcodec_2dvenc_8c_source.html) and [DV audio demuxing](https://ffmpeg.org/doxygen/trunk/libavformat_2dv_8c_source.html)
