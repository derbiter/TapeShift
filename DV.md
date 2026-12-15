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
frames examined. Detailed events stop at 100 per clip.

| Finding | What to review |
| --- | --- |
| `video_sta` | Nonzero video block status. Hex A can mean a previous-frame replacement, C a next-frame replacement, E unspecified concealment and F an error. The count beside each code is the number of flagged blocks in that frame. |
| `audio_errors` | Entire embedded DV audio blocks filled with the reserved invalid sample code, based on the AAUX audio format. Listen to the corresponding section of both copies. |
| `ambiguous_aaux` | Conflicting or unsupported embedded audio format codes. |
| `dif_structure` | Unexpected sequence, section, block number or PAL/NTSC flag. Payload checks skip this frame because its block positions are uncertain. |
| `incomplete` or `unsupported` | A short frame, unreadable stream or unsupported DV profile prevented a complete check. Keep the file for review. |

Some AVI files carry separate PCM and lack embedded audio source packs.
TapeShift reports that gap and checks the exposed audio tracks in the
regular verifier. Individual bad audio samples, timecode breaks, unmarked
concealment and errors introduced before DV recording can escape detection.
Transcoded ProRes cannot supply the original DV status bits. Keep originals
and compare independent captures when defects matter.

## Technical references

- [DVRescue frame and block error definitions](https://mipops.github.io/dvrescue/sections/dvrescue_documents.html#sta)
- [MediaArea DV Analyzer audio error examples](https://mediaarea.net/DVAnalyzer/audio-errors)
- [FFmpeg DV block layout](https://ffmpeg.org/doxygen/trunk/libavcodec_2dvenc_8c_source.html) and [DV audio demuxing](https://ffmpeg.org/doxygen/trunk/libavformat_2dv_8c_source.html)
