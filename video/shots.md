# Ops Agent video: shot list

A walkthrough of 90 seconds or less for a freelancer's portfolio (viewers: people hiring for AI automation of client work).
Voice-over, burned-in captions, no music, soft UI sounds, 1920x1080. Built with the same method as the Lead Router and
Ask Your Data videos.

One continuous take of the real app (local production build, demo data, the recorded AI run), plus the closing card.
Lines marked `"cut": true` in `script.json` (the rejected draft, the kill test, the dates, the GitHub tests) are voiced but left
out to keep it short; remove the mark to bring one back.

| Scene | Picture | Notes |
|---|---|---|
| Opening | 3 quick cuts from the take | 0.8 s each |
| What it is | Home page | captions right of the opening panel |
| A messy tracker | The tracker before a run | |
| The agent at work | Run now, its steps at real speed | a note says the AI answers are saved ones |
| A person decides | First draft, its evidence, an edit, hold to approve | zoom on the evidence |
| A crash, on purpose | Second draft with "Try to break it" | |
| Sent only once | Outbox, then "Try sending it again" | zoom on the line about the crash |
| Every step on record | The trace, one step opened, the human decisions | |
| End card | Demo and code links | poster frame |

Beside a draft card, captions sit in the empty left column. The site's footer is hidden, because captions go there.

Rebuild: `python3 video/voice.py job`, voice it on Colab (see `video/voice.py`), `python3 video/voice.py install`, save the
output of `make kill-test` as `video/work/kill_test.txt`, start the app (`make api` with no AI keys, a production build of
`web/` on port 3000), `node video/capture.mjs`, `python3 video/build.py`.
The click sounds in `video/work/sfx` come from the Lead Router video and are not in git.
