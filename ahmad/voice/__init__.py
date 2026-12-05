"""Owner-side audio frontend. Runs as the owner (the mic and speaker stay with them) and talks to ahmad core
only through its named pipe. Heavy imports (numpy, faster-whisper, kokoro) are lazy and need the `voice`
extra."""
