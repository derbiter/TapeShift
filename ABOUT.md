# About TapeShift

TapeShift streamlines DV/MiniDV/Hi8 ingest with Python and FFmpeg, producing high‑quality ProRes masters and lightweight proxies for editorial. It grew from a real‑world archiving workflow where tapes were digitized to CF cards (FAT32), requiring robust handling of split captures; export duration is no longer artificially capped by default.

**Goals**
- Speed: sensible parallelism + per‑job threading
- Safety: no destructive deletes; guarded temp handling; skip on path collisions
- Quality: deinterlacing, correct NTSC/PAL color tags with graceful fallbacks
- Convenience: Resolve‑ready folder structure, retry, dry‑run, overwrite
