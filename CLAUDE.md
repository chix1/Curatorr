# Rules for this repository

**The repository and its image are public.** Never commit keys, tokens, addresses, paths, titles, logs or screenshots from a real server.
Tests make their own films (`tests/make.py`) with invented names.

- Something removes or replaces a user's file only after a check that can say no. A new way to change files needs a test that shows
  what happens when it goes wrong
- `RULES.md` and `curatorr/rules.py` say the same thing. Change both
- Don't rebuild what Bazarr, Muxarr, Radarr, Sonarr, mkvtoolnix, ffmpeg or ffsubsync does. Call them, and check the result
- Nothing outside the night window may touch a disk, except files that were just imported or asked for by hand
- The page: little text, full width, live, nothing hidden behind arrows
