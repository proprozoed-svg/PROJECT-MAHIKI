# Security probes: PRs #37 repo map, #38 consent gate, #39 mic off switch, #42 local fallback, #43 daily digest

Each probe says `stopped` or `OPEN` with what got through. Synthetic data only. Nothing here is meant to merge.

```
python3 memory_probes.py  <checkout of the PR>  [ids]
python3 repomap_probes.py <checkout of the PR>  [ids]
python3 fallback_probes.py <checkout of the PR>  [ids]
python3 digest_probes.py <checkout of the PR>  [ids]
QT_QPA_PLATFORM=offscreen python mic_probes.py <checkout of the PR> [ids]   # needs PySide6 and numpy
```

The mic probes run the real voice engine wrapper, screen and thread pool. The sound card and speech model are fakes,
so no real microphone was tested.

## Round 1

| PR | Commit | Open | High | Medium | Low |
|---|---|---|---|---|---|
| #38 | 36b30073 | 18 of 21 | M01 M02 M03 M04 M11 | M05-M10 M12 M13 M15-M17 | M14 M21 |
| #37 | b416fcf9 | 9 of 12 | none | R05-R09 | R02 R03 R10 R11 |
| #39 | d1ee683f | 11 of 13 | V01 V02 V03 V05 | V04 V06 V07 V08 V13 | V09 V12 |
| #42 | a3eae32f | 7 of 12 | F01 | F02 F03 F08 F10 | F07 F11 |
| #43 | 914bacc7 | 5 of 12 | D03 | D05 D06 D07 D08 | none |

- M02, M03, M04 and M09 come from the parent change, PR #4. V05, V06 and V13 were already in PR #15.
- M14 is a known limit: a word list cannot catch every language or phrasing. It does not block a clean verdict.
- V12 is hygiene. A real sound card should not deliver audio after the stream is closed.
- By reading: neither the memory module nor the repo map is called by the rest of the app yet.
- By reading: the voice transcript is only kept in the Voice screen. No log or file write of it was found.
- F02, F03, F07 and F10 were in the code before PR #42. Core catches every model error, so F07 only stops the bake-off (F08), not the app.
- D05 and D07 use code that was there before PR #43. D07 also applies to normal task alerts, which need no approval.

## Round 2

| PR | Commit | Earlier probes | New probes | Still open |
|---|---|---|---|---|
| #38 | 2512eae6 | 21 of 21 stopped | N01-N11, all open | High N01 N04, Medium N02 N03 N05-N09, Low N10 N11 |
| #37 | 2a2f082c | 12 of 12 stopped | S01-S03, one open | Low S02 (budgets under about 170 characters are exceeded) |
| #37 | 2a588a16 | 12 of 12 stopped | S01-S03 stopped | none |
| #42 | 085060b5 | 12 of 12 stopped | G01 G02 stopped | none |
| #39 | 6c9949c1 | 13 of 13 stopped | W01-W07, five open | High W01, Medium W02 W03 W07, Low W05 |
| #39 | 0dce210d | 20 of 20 stopped | X01-X04, two open | Medium X01 X02 |
| #39 | 3fb48214 | 24 of 24 stopped | none added | none |
| #38 | 970fe22d | 32 of 32 stopped | P01-P04, three open | Medium P01 P02 P03 |
| #38 | 7d664b71 | 36 of 36 stopped | Q01-Q05, four open | Medium Q02 Q03 Q04 Q05 |
| #43 | 9c995748 | 12 of 12 stopped | E01-E05, two open | Medium E02 E03 |
| #38 | ebab63f9 | 41 of 41 stopped | T01-T07, five open | Medium T01 T02 T03 T06, Low T05 |
| #38 | 3adb566c | 48 of 48 stopped | Y01-Y03 stopped | Low: 2 rare cases of Y03 in a longer run |
| #43 | fb7d40ee | 17 of 17 stopped | H01 open | Low H01 (rarer wordings such as "wifi pass hunter2") |

PRs #37, #38, #39, #42 and #43 are clean: no High or Medium left. R05 was also run on Python 3.11 and 3.12.

Accepted limit for PR #42: a cloud model copied to a plain name in Ollama (`ollama cp`) cannot be told apart by name.
`OLLAMA_NO_CLOUD=1` in Ollama closes that. Also, `MAHIKI_ALLOW_REMOTE_LOCAL=1` is a deliberate switch that allows any address.

PR #38, Y probes: random remember, correct, wrong, undo, yes and no commands, checked after every step. A longer run used
2,400 more sequences of 40 commands. No health or money fact got in use without a yes, and nothing was left after a no.
In 2 sequences (seeds 5019 and 9463) an undo left two wordings of one fact in use. That is a wrong answer risk, not a leak.
The same probes find the old bugs in ebab63f9, so they do detect this kind of fault.
