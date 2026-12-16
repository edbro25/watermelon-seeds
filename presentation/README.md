# Presentation walkthrough

`walkthrough.mp4` is a 91-second walkthrough of Watermelon Seeds for presentations. It shows a real run
of the app on a Creative Commons video, with a placeholder voiceover (Apple's Samantha voice).

The demo video is "Startup Founder, Geoff Graham on Building a Business During a Recession" from the
Foundation for Economic Education, licensed Creative Commons Attribution (CC BY). The video credits the
source on screen.

## It never touches the real app

- `setup_demo.py` creates its own home in `presentation/.work` (database and video library). The engine
  runs with `WS_HOME` pointed there, so the real database, videos and background scheduler aren't used.
- The demo accounts are ids 901 to 903. None of them has a login in the Keychain, and setup refuses to run
  if one ever does.
- `server.py` serves the real app UI against that home. It refuses anything that reaches a platform:
  run-due, connect, tiktok-creator and collect-metrics. Scheduled demo posts stay queued in the demo
  database.
- The Performance scene uses sample numbers and is labelled "Sample data" on screen.

## Remake it

```bash
engine/.venv/bin/python presentation/setup_demo.py --fresh
engine/.venv/bin/python presentation/server.py          # leave running
cd presentation && node capture.mjs "https://www.youtube.com/watch?v=cVGS1buFM9Q"
# voiceover: one line per scene in script.txt, saved as .work/vo/NN.wav
../engine/.venv/bin/python render.py                    # writes walkthrough.mp4
```

To use a different voice (for example ElevenLabs), replace the `.work/vo/NN.wav` files and run
`render.py` again. The scenes stretch to fit each line. `crops.json` sets the camera framing for each
scene, and `.work/perf_sample.png` is the sample Performance screenshot.
