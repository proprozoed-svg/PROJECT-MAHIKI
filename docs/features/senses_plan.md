# Senses plan for Mahiki

Scope: camera, microphone and screen sensing. Source of every card: `docs/features/senses.json`.
Layout: the Galaxy J6 (4 GB RAM) is a client only. All models run on the Mac server.

## Rules first
- Local only: no sensing data leaves the Mac or the phone. (SNS-086, SNS-114, SNS-139, SNS-158)
- Each sense has its own permission gate and a visible indicator. (SNS-129, SNS-137, SNS-097)
- Short retention with delete. (SNS-099, SNS-122, SNS-121)
- Never build: emotion inference (SNS-039), public face identification (SNS-040), keystroke logging (SNS-131), medical image diagnosis (SNS-048, SNS-049, SNS-050).
- Bystander faces: blur before storage (SNS-098) is still lead, so treat it as a to-do, not a fact.

## Camera
- Object detection on frames: SNS-008 (Frigate; its docs say a GPU or accelerator is highly recommended).
- Zones and privacy masks, set per camera: SNS-069.
- Presence from camera: SNS-009 (needs SNS-008 first).
- Search past events: SNS-013 (filters by date, object, camera; text search not on the page).
- Scene description with a local VLM: SNS-005 and SNS-163 (send one frame to the model).
- Multi-camera: SNS-089, two or three webcams only.
- Skip for now: SNS-057, SNS-104, SNS-119 (cars and drones).

## Microphone
- Gate audio first: SNS-018 (Silero VAD, MIT).
- Speech to text: SNS-017 (Whisper large-v3-turbo, MIT, about 6 GB VRAM per the README, using the README's relative speed). Latency budget: SNS-088 (design target, not measured).
- Wake word: SNS-024 (openWakeWord, code Apache 2.0). Pre-trained models are CC BY-NC-SA 4.0, so retrain before any commercial use.
- Sound events: SNS-156 (Mac built-in classifier, on device); SNS-021 is partial (PANNs, mAP 0.439, class count not confirmed).
- Alerts: SNS-084 (doorbell and alarm), SNS-139 (on device).
- Speaker work: SNS-019 and SNS-020 (diarization and voice ID), later.

## Screen
- Start with the window, not the full screen: SNS-157 (Mac 15 or later, Screen Recording permission).
- Text from the screen: SNS-132 (Vision on device), SNS-135 (custom word list), with SNS-002 as the search front end.
- Describe the screen: SNS-005 (qwen3-vl:8b, measure RAM on the target Mac; Ollama lists disk size only).
- Fallback when no accessibility tree: SNS-004 (large, partial on the AX side).
- Clipboard and selection: SNS-041.
- Timeline like Recall: SNS-001, only with SNS-121 admin controls and SNS-122 retention.
- Permission gate that is always visible: SNS-129, SNS-137.

## RAM and model picks (Mac server)
- qwen3-vl:8b: 6.2 GB on disk (Ollama). RAM is not published; measure it.
- gemma3:12b: 8.2 GB on disk (Ollama), for scene description if RAM allows.
- Whisper turbo 809M params, about 6 GB VRAM per the README; tiny is about 1 GB.
- Mac with 16 GB: keep weights under about 9 GB, one VLM at a time.

## Near-duplicates
Cross-links are in each card's `related` field. Build one of each pair: SNS-005 / SNS-053 / SNS-163; SNS-017 / SNS-158; SNS-026 / SNS-123 / SNS-154.

## Not verified
- AX accessibility permission details (SNS-003, SNS-055).
- Apple idle-time API permission (SNS-133, SNS-134).
- Qwen3-VL RAM figure.
- Bystander blur (SNS-098) and typing-rhythm card (SNS-082): lead only.
