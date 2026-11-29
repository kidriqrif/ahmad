"""Owner-side audio frontend. Runs as the owner (mic, speaker and PipeWire stay with them) and talks to
ahmad core only through /run/ahmad/core.sock. Heavy imports (numpy, faster-whisper, kokoro) are lazy and
need the `voice` extra."""
