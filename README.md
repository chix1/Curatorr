# Curatorr

Finishes the films and series you already have: one normal subtitle per language, only the original sound, right metadata, MKV.
By itself, at night, and without removing anything before it is certain.

Curatorr doesn't do the work the other programs do well. It decides *when*, checks the result, and undoes it if it isn't right.

| Program | Does |
|---|---|
| **Bazarr** | Finds subtitles, takes sound descriptions out |
| **Lingarr** | Translates what can't be found, with the AI you choose there |
| **Muxarr** | Removes other languages on import, cleans track names |
| **Radarr / Sonarr** | Says what each file is, blocks bad releases, gets new ones, renames |
| **Plex** | Gets its matches corrected, reads changed files again |
| **mkvtoolnix, ffmpeg** | Rewrites files and headers. Never re-encodes |
| **ffsubsync, subcleaner** | Syncs, finds ads |

What happens to a file, and what has to be true first, is in **[RULES.md](RULES.md)**.

## Install

```sh
docker run -d --name curatorr -p 8622:8622 \
  -e PUID=99 -e PGID=100 -e TZ=Etc/UTC \
  -v /mnt/user/appdata/curatorr:/config \
  -v /mnt/user/data:/data \
  ghcr.io/chix1/curatorr:latest
```

Give it the same media folder as Radarr and Sonarr, with write access. If the path inside is different, Curatorr finds that out.
On Unraid, use [`unraid/curatorr.xml`](unraid/curatorr.xml).

1. Open `http://server:8622` and connect Radarr, Sonarr, Bazarr, Muxarr, Plex and Lingarr
2. Under *Connections*, press *Add to Radarr and Sonarr*, so new files are known at once.
   The same page tells what is set up wrong in the other programs, and where to change it
3. It starts in **preview**: it reads files and shows what it would do, and changes nothing in the library. Open a film and press *Do this one for real* to try it on that
   film alone. Turn on *Automatic* when it looks right

**Muxarr:** keep the profile you have, as long as it keeps subtitles in your languages, SDH included. Curatorr takes them out of the file when
they are safe. Turn off *Clear file title* in Muxarr if you want titles inside the files, and turn on *Skip hardlinked files*.

**Bazarr:** a language profile with your languages.

**Lingarr** (optional): add the AI and its key under *Services*, and turn on *Use batch translation*. Curatorr asks before anything is translated, unless
you set it to always. Leave Lingarr's own *Automation* off, or it translates before Bazarr has looked.

`CURATORR_PASSWORD` puts a password on the page (any user name). Without it, anyone on your network can open it.

**Homepage:**

```yaml
widget:
  type: customapi
  url: http://server:8622/api/status
  mappings:
    - {field: percent, label: Finished, format: percent}
    - {field: needs_you, label: Needs you}
    - {field: saved_gb, label: Saved, suffix: " GB"}
    - {field: status, label: Now}
```

## Undo

Every subtitle that was in a file or next to it is in the archive, and *Put back* on the file's page restores it. Sound tracks that were removed
and the old container are not kept.

## Development

```sh
pip install -r requirements.txt pytest
CURATORR_CONFIG=/tmp/c uvicorn curatorr.web:app --port 8622
pytest                    # needs ffmpeg and mkvtoolnix; makes its own small films
```

`tests/real/run.py` runs the finished image against the real Radarr, Sonarr, Bazarr and Muxarr. CI does that before an image is published.
