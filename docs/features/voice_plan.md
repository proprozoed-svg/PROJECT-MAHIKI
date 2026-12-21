# Mahiki voice pipeline plan (from high-fit cards)

Source: `docs/features/voice.json` (282 cards). Card ids in brackets. Fit and licence fields are rule estimates; check the licence file before shipping.

## Shape
- Galaxy J6 (4 GB RAM): wake word and VAD on the phone, then stream audio over LAN.
- Mac server: STT, LLM, TTS, turn logic, barge-in.
- The J6 only sends audio after the wake word and VAD, and plays back the TTS audio.

## Stage picks

| Stage | Pick | Fallback | Why (cards) |
|---|---|---|---|
| Wake word | openWakeWord, custom phrase trained locally [VC-01, VC-02, VC-114] | Porcupine, needs AccessKey and pricing check [VC-282, VC-100] | Code is Apache-2.0, but pre-trained models are CC BY-NC-SA, so train our own phrase [VC-01, VC-194] |
| VAD | Silero VAD [VC-04, VC-167] | Energy threshold with push-to-talk [VC-152] | MIT per LICENSE file; 2 MB model; 8 or 16 kHz [VC-188] |
| STT (Mac) | whisper.cpp small, int8/quantized; Core ML encoder on Apple silicon [VC-06, VC-186, VC-203] | faster-whisper int8 on CPU [VC-185] | MIT; small model 852 MB memory [VC-06]; Core ML more than 3x faster on ANE [VC-203] |
| STT (J6, offline) | whisper.cpp tiny or base on Android [VC-101] or Vosk small English/Hindi [VC-38, VC-93] | Stream to Mac | tiny ~273 MB, base ~388 MB memory [VC-101]; Vosk models ~50 MB [VC-38] |
| Turn detection | Silence-based end of turn, tuned [VC-15, VC-074] plus push-to-talk option [VC-152] | Semantic turn model [VC-322] | LiveKit turn models have a separate license; read it before use |
| LLM | Local model on Mac (see project research note on model picks) | Smaller model on Mac | No LLM card in the set; RAM must come from the research note, not measured here |
| TTS | Kokoro 82M, Apache-2.0, Hindi voices graded C [VC-10, VC-192] | Pocket TTS, CPU, cc-by-4.0 [VC-104]; macOS built-in voices [VC-139] | Kokoro is small and CPU-friendly; Hindi quality is low (grade C) |
| Barge-in | Echo cancel plus VAD stops playback [VC-14, VC-92, VC-29, VC-239] | Push-to-talk stop [VC-42, VC-80] | WebRTC APM does echo cancel [VC-29]; stop word must not be the only stop [VC-42] |
| Hindi/English code-switch | Whisper multilingual for STT [VC-129, VC-198] | Vosk Hindi [VC-93] | Hinglish quality unmeasured [VC-129] |

## Mac RAM need (what the cards state)
- whisper.cpp small: about 852 MB memory [VC-06]; base about 388 MB [VC-06]
- faster-whisper small int8 on CPU: 1477 MB RAM [VC-185]
- Kokoro 82M: small; memory not stated on card [VC-10]
- LLM: not on any card. Take it from the project's local-model research note and check with a test.
- Plan: STT plus TTS together fit in a few GB; the LLM decides the total.

## What the J6 client streams
- Idle: openWakeWord and Silero on device (CPU; fit estimate "partly" [VC-01, VC-04]).
- After wake: stream 16 kHz mono audio frames to the Mac until end of turn.
- Receive: TTS audio chunks; play with echo cancel if available.
- No model above tiny/base runs on the J6 [VC-101].

## Latency budget (numbers the cards state)
- End of turn: set silence threshold; OpenAI semantic VAD default not stated [VC-15].
- STT (small, CPU, int8): about 0.13 x audio length (1m42s for 13 min) [VC-185, derived]. A 5 s utterance is about 0.7 s.
- STT (GPU, large-v2, int8): about 0.08 x audio length [VC-06, derived].
- LLM: not stated on any card. Measure.
- TTS: not stated on any card. Measure.
- Speech-to-speech loop (reference only): Moshi 200 ms on GPU [VC-13]. Not our stack.
- Target: keep total under 2 s from end of speech to first TTS audio. This is a goal, not a sourced number.

## Unknowns to measure on the user's Mac
1. Time to first token and tokens/s for the chosen local LLM at 4-bit and 8-bit.
2. RAM peak for STT + LLM + TTS running together (Activity Monitor during a 10-minute session).
3. whisper.cpp small vs base accuracy on real Hindi, English and Hinglish clips (word error count on 20 clips).
4. Kokoro Hindi voice quality (4 voices, grade C) vs svara-TTS (3B, may be too big) [VC-33, VC-106].
5. Silero and openWakeWord false accepts and misses in the room (30 min of real audio).
6. End-of-turn timing: silence threshold that avoids cut-offs without adding lag.
7. Echo cancel quality: does barge-in trigger on the assistant's own voice?
8. Core ML encoder gain on the user's Mac vs CPU-only (first run slow) [VC-203].
9. Licence files: Silero LICENSE, openWakeWord models, Kokoro, LiveKit turn models [VC-04, VC-01, VC-10, VC-322].
10. J6 test: whisper tiny/base memory and speed; Kokoro on J6 at all; battery drain of always-on wake word [VC-101, VC-41].
11. LAN streaming: frame size and packet loss on home Wi-Fi.
12. Porcupine pricing and AccessKey terms if chosen as fallback [VC-100].

Unverified here: Rhubarb licence [VC-139], Vosk live test [VC-38], Alarm APIs [VC-278].
