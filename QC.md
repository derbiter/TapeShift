# Visual review

Start with the recording totals and Finder warnings. Search the evidence
tables by filename or issue and select a column header to sort. Expanding
a same-rate comparison shows one timeline per recording. Teal spans are
matching runs. Gray spans are unverified. Orange marks estimated encoded
DV event locations when counts agree. Very short events can be subpixel.
Use the numeric frame and sample coordinates for precise review.
The HTML contains its own styles, a fixed local script allowed by a content
security hash, and embedded images. Evidence is readable without JavaScript.

The verifier embeds up to six review examples in the local HTML report.
Use `--previews N` (0 to 48) to adjust the limit. Zero skips thumbnail generation.

```bash
./tapeshift.sh verify "/Volumes/Archive/Tape 01" --previews 8 --output "$HOME/Desktop/Tape01-audit"
```

- **Possible recovery** prioritizes a DV video marker between two matching
  runs when the matching runs imply the same local offset and the peer lacks
  reported markers in that interval. Unequal gaps have no automatic frame
  pairing. An apparent match can still contain concealed pixels.
- **Visual difference** shows the first frame of a range where the small
  grayscale fingerprints differ beyond the comparison threshold. When a
  pair has no such ranges, **Pixel hash difference** shows a decoded pixel
  mismatch. Compression and deinterlacing can change both tests.
- Each pair gets a turn before another range from the same pair is shown.
  Short visual differences get priority. **Overlap evidence** links to the
  matching ranges and audio checks. Audio-only differences have no picture
  samples. The frame review is a sample and can omit differences.
- Frame numbers start at zero in the decoded output of each file. Times
  approximate elapsed time from the nominal frame rate. Use the frame numbers
  to locate exact discrepancies. For 2× comparisons, the faster file advances
  by two frames per step and retains the detected field phase.
- A **DV** example uses the encoded DV frame number as an estimate when the
  number of DV frames agrees with the decoded count. If a same-rate overlap
  covers that frame, TapeShift also shows the first aligned counterpart
  without reported issues. A decoder can conceal the damage in the displayed
  picture. Check neighboring frames as alignment can shift in damaged streams.

FFmpeg reads each selected file from the beginning up to the last selected
frame in one pass when fresh previews are needed. Each clip gets up to 180
seconds. If a file is unreadable, an extraction times out or the frame count
returned is unexpected, that file's previews are marked unavailable. Frame
selection and thumbnail failures never change keeper decisions.

The standalone report embeds compressed JPEG images. Open the original files
at full resolution and check audio, metadata and independent backups before
cleanup. Treat the report and its cache as private copies of archive material.

A resumed scan may reuse cached previews. Setting `--previews 0` affects
only the new report and leaves earlier reports and caches intact. To avoid
retaining thumbnails and persistent scan data for a new audit, use
`--previews 0 --no-cache` with a fresh output directory. The JSON report
omits the JPEGs.
