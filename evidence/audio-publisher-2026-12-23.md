# Talkback publisher follow-up

This is manual static evidence from the previously supplied matching ARM64 companion APK. It reuses the established artifact identity and extraction; no APK, native library, account or camera was executed. It is not a successful REA native decompilation.

`libcore-stream.so` SHA-256: `edc1d13f1a47a86d4c5720ab44909615185de2b2f5273cad8af80383fa0f6f36`.

LLVM disassembly of `hero::AudioPublish::publishThread`, entry `0x4a854`, size `0x7f4`, contains construction of FFmpeg arguments for `s16le` input, `16000` Hz and one channel, followed by AAC encoding. It also contains RTSP-over-TCP output and a local RTP output branch, plus an optional `latm` RTP flag. The strings are anchored to their instruction addresses in the local analysis record. These are command-construction observations, not an observed successful audio transmission.

The earlier stream-manager audio-call setup/teardown endpoint is separate from the video viewing session. Completing talkback still requires establishing the exact HCP01 session request/response contract and connection-type selection, delivering microphone audio through an HA-supported frontend path, and testing playback and cleanup on the camera. The existing receive-only video relay does not provide that return channel. This initial finding did not establish microphone support or successful talkback.

## 0.4.0 follow-up

REA 7.2.0 with Hopper subsequently opened a digest-verified private copy and produced pseudocode/assembly for `AudioPublish::publishThread` at `0x4a854`. Retained dossier `ev_8bc15f71f190f409d250e077edf81000a7f9e5a8d4fdc1205b36eb11f381d9ca` and pseudocode projection `ev_56241e7df9f17bb864bb5d46bfba9a12620cbe203f753ce3662bc6856a94cdaa` corroborate the ordinary PCM/AAC/RTSP argument construction. These are provider-specific static representations, not original source or a runtime transmission. Hopper's inferred boundaries merge some neighboring stream-manager functions; those dossiers do not complete the exact HCP01 session contract. Full local evidence was retained without executing the APK or contacting an account.

The HA microphone signalling path is now implemented through the separately installed Apache-2.0 go2rtc client, with 44 offline controller tests plus camera/options checks. A separate relay camera class declares microphone support only when explicitly configured; the default cloud/HLS camera does not. This does not supply or verify the HCP01 speaker backend. See [the setup limits](../FEATURES.md#talkback-and-qubo-recording-playback). The reference project's documented boundary was consulted; its protected-media implementation was not inspected or copied.
