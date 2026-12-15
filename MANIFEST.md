# Source and derivative manifests

Every newly encoded master or proxy gets its own JSON record. Keep the sidecars
with the MOVs. The folder tree can move as a unit.

```text
Tape 01/
  Clip.AVI
  PRORES/Clip.mov
  PRORES/Clip.mov.tapeshift.json
  PROXIES/Clip.mov
  PROXIES/Clip.mov.tapeshift.json
```

Schema `tapeshift.transcode/1` records source and output filenames relative to the
source folder, file sizes, SHA-256 digests, stream summaries, UTC creation time,
FFmpeg version, encoder and profile, color tags, deinterlacing, scale filter,
audio codec and optional duration cap. Encoding reads each source once for its
digest, then reads back each new MOV for its digest. The extra I/O can matter on
network drives. Record filenames and hashes may be private.

The `checks` fields summarize validation before publication. Each new MOV must
contain frames and have the same number of audio streams as the input. Frame
count and duration checks show `skipped` when source information is unavailable
or a duration limit was requested. The source frame count may be null when
FFprobe cannot supply it. These checks do not detect every capture glitch.

## Interpreting verification

| Status | Meaning |
| --- | --- |
| verified | Both scanned files match their recorded sizes and SHA-256 digests. |
| missing | No sidecar was found for this MOV. Earlier TapeShift versions did not create them. |
| unresolved | A required file or digest is absent from the current scan. Include both files in the same scan. |
| mismatch | The source, derivative or both differ from the record. Keep the files and investigate. |
| invalid | The record is unreadable, unsafe, unsupported or inconsistent with the path layout. |

The verifier compares scanned media only. It never opens a media path taken from
JSON. A matching record shows that the recorded bytes are still present. Records
are unsigned, so use trusted copies and also review image and audio findings.

## Skips and interrupted writes

Dry runs and skipped outputs create no records. Regenerating a missing proxy
updates only that proxy's record. The encoder refuses to replace malformed,
symlinked or unrelated records, including under `--overwrite`. It can refresh
an existing TapeShift record for the same source and destination when
rebuilding a missing output or explicitly replacing one.

TapeShift stages the records, validates the outputs, then publishes each MOV
followed by its record. There is no atomic transaction spanning both files.
An interruption can leave a missing or stale record or a temporary file.
An error writing the final record marks the job failed. Keep the originals
and inspect the outputs before deciding whether to regenerate them. Rerunning
without `--overwrite` skips existing MOVs and leaves their provenance untouched.
