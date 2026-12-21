# Mahiki creator stack (draft)

Picked from high-fit cards only in `create.json` (rating `high`). One pick per job.
Setup: Mac is the server and runs the local model. Galaxy J6 (4 GB RAM) is a client only: it sends a request and shows the result. It never runs a model.

Licence and RAM figures come from the opened pages cited. "Not checked" means the page I read did not state it.

| Job | Pick | Card | Licence | RAM on the Mac | What the J6 client does |
|---|---|---|---|---|---|
| Code (run local models) | llama.cpp | LOCAL-02 | MIT (opened GitHub page) | Model weights must fit; the local model note says keep under about 9 GB on a 16 GB Mac | Sends a prompt, shows the reply. No model on the phone. |
| Code (safety) | Gitleaks | SEC-02 | MIT (opened repo) | Small; scans files on demand | Shows a leak warning from the Mac scan |
| Docs | OCRmyPDF | OCR-01 | MPL-2.0 (opened repo) | Low; CPU OCR is slow on long scans | Photo of a page goes to the Mac; searchable PDF comes back |
| Media | whisper.cpp | MEDIA-02 | Whisper model MIT (openai/whisper page); whisper.cpp licence not checked | Whisper table: small about 2 GB, base about 1 GB | Records a voice note; subtitles come back |
| Data | pandas | SHEET-04 | BSD-3-Clause (opened repo) | Depends on the table size; not measured | Asks a question; a table summary comes back |
| Study | Anki | EDU-03 | Not checked (page did not state it) | Low; local app, no model | Shows today's review cards; the Mac holds the deck |
| Research | Chroma | RAG-03 | Apache 2.0 (opened page) | Depends on index size; not measured | Asks a question; cited passages come back from the Mac |

## Notes
- Gaps: Anki and whisper.cpp licences still need checking on their repos. No RAM numbers were measured on a Mac here.
- Pick order is by job, not by rank.
- Card ids: LOCAL-02, SEC-02, OCR-01, MEDIA-02, SHEET-04, EDU-03, RAG-03.

## Build order: first 10 integrations (smallest first)
1. Gitleaks (SEC-02): one command, MIT, no model. Proves the Mac-to-phone path.
2. pandas (SHEET-04): table summary, BSD-3, no model. Proves data handling.
3. Chroma (RAG-03): local index and search, Apache 2.0. Needed for research.
4. Anki (EDU-03): once the licence is checked. Study job without a model.
5. OCRmyPDF (OCR-01): docs job; the photo path from the J6.
6. whisper.cpp (MEDIA-02): media job; voice notes from the J6.
7. llama.cpp (LOCAL-02): the local model runner; needed before any model-backed step.
8. Zotero (RES-16): reference manager; free per its page, licence not checked.
9. Pandoc (DOC-06): document conversion; licence not checked.
10. qpdf (DOC-09): PDF repair; Apache-2.0 (opened repo).

Steps 1 to 3 need no model. Steps 4 to 10 need the Mac to be on.
