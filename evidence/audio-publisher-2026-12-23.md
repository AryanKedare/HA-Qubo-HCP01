# Talkback publisher follow-up

This is manual static evidence from the previously supplied matching ARM64 companion APK. It reuses the established artifact identity and extraction; no APK, native library, account or camera was executed. It is not a successful REA native decompilation.

`libcore-stream.so` SHA-256: `edc1d13f1a47a86d4c5720ab44909615185de2b2f5273cad8af80383fa0f6f36`.

LLVM disassembly of `hero::AudioPublish::publishThread`, entry `0x4a854`, size `0x7f4`, contains construction of FFmpeg arguments for `s16le` input, `16000` Hz and one channel, followed by AAC encoding. It also contains RTSP-over-TCP output and a local RTP output branch, plus an optional `latm` RTP flag. The strings are anchored to their instruction addresses in the local analysis record. These are command-construction observations, not an observed successful audio transmission.

The earlier stream-manager audio-call setup/teardown endpoint is separate from the video viewing session. Completing talkback still requires establishing the exact HCP01 session request/response contract and connection-type selection, delivering microphone audio through an HA-supported frontend path, and testing playback and cleanup on the camera. The existing receive-only video relay does not provide that return channel. No microphone support or successful talkback is claimed in this release.
