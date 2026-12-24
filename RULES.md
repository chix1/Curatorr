# The rules

What Curatorr does with a file, and what has to be true first. The code that decides is `curatorr/rules.py` and
`curatorr/subs.py`; `tests/test_rules.py` has one test per line here that can go wrong.

**When something is uncertain, nothing is removed.** A failed attempt leaves the file and its folder exactly as they were.

## Goal per film and episode

1. An MKV file that plays to the end
2. Only the original language as sound
3. One normal subtitle file per language next to it (default Swedish and English). No SDH, no forced
4. No subtitles inside the file
5. Metadata that says what the film is, and what the picture is, and nothing else

## When a file may be touched

| Rule | Why |
|---|---|
| Never while it is hard linked. Not even its header | It is still seeding. Subtitle files next to it may be made ready meanwhile |
| Never while somebody watches it in Plex, or Muxarr is working on it | |
| Never rewritten during its first 2 days, or while Radarr/Sonarr is fetching another release | It may be replaced again |
| Only at night (01–07), except files that were just imported | Disks stay asleep. New files are on a disk that is awake |
| One folder at a time, and one disk at a time once it is known which disk a file is on (Unraid tells) | |
| Sonarr reads a series again once, after its last episode for now | It can only read all of it |
| A finished file is never read again, unless Radarr/Sonarr has another file or its size changed | |
| A changed rule, year, id or name makes finished files be weighed again, from what is known about them. Only those that no longer fit are read | |
| What is only waiting is looked up through APIs | |
| Seeding files get one look at their link count a day | |

## Subtitles

Before anything else, every text subtitle inside the file and next to it is copied to the archive (`/config/vault`), read back and
compared. The archive belongs to the film, not to the file, so it survives a replaced file.

**A subtitle is approved** when all of this is true:

- the text itself is in the right language, whatever the file name says
- it isn't SDH, isn't forced, has no broken characters
- it has at least 45 % as many lines as the film's own subtitle, and doesn't run past the end
- its timing fits. It is laid on top of a subtitle that came inside the video (any language: people speak at the same time in all of
  them), as a whole and in up to eight parts. The whole has to fit within 0.7 s and every part
  within 0.9 s: correct translations by different people lie up to 0.6 s apart. That finds a subtitle that is late, one for
  another framerate, one for another cut, and one for another film
- only picture subtitles inside (PGS, VobSub): when they are shown is used instead
- nothing inside: the two languages are laid on top of each other. When they don't follow each other, the film's sound decides which one is
  right, and the other is synced to it. If the sound can't tell, you are asked

**The ladder**, per language. The first step that gives an approved subtitle wins:

1. The one that is already next to the film
2. A normal one from inside the file
3. The one next to the film, synced with ffsubsync
4. An SDH one, with the sound descriptions taken out by Bazarr
5. From the archive, if the film was replaced: synced to the new file
6. Bazarr's own search, at most once a week. Bazarr has the first 2 days to itself
7. Bazarr's hits up to 20 points below its limit, best first, at most three. Only when there is a subtitle inside the file to prove the
   timing with. Each is synced, checked, and thrown away if it doesn't pass
8. Translated by Lingarr from the approved one in the other language. Asks first, unless set to always, and then at most 10 a day.
   See below.
   *Keep waiting* is remembered, and not asked again
9. Waits, and tries again in a week, or as soon as Bazarr finds something

**Translation.** Lingarr chooses the AI and holds its key. Only the words are sent, 250 lines at a time, so the times can't change and a long
film doesn't run out of room in the middle of an answer. Finished parts are kept, also after a restart. A line that came back empty, untranslated or
with the AI's own words in it is asked for once more. More than 1 % left: the translation isn't used, and you are told. If half of the
first part fails, the rest is never sent. The result is judged like any other subtitle, and archived.

Ads are pointed out by subcleaner, and only lines that look like an ad or a credit are removed.

A film whose original language is the first language in the list needs only that one.

**Embedded subtitles are removed** when every language has an approved file, and every text track in your languages is in the archive.
A picture subtitle without a language stops it, since nobody knows what would be lost, and so does one whose replacement can't be proved to be in
time. Picture subtitles are not archived.

**Extra subtitle files** (SDH, forced, doubles, other languages) are removed when every language has an approved file. They are in the archive.

## Sound

- A track goes only when another track is certainly the original language, by its own language tag and by Radarr/Sonarr
- Commentary and audio description go
- A track without a language stays, unless it is the only candidate and the release name agrees: then it gets its language
- Two tracks in the original language both stay
- No track in the original language: nothing is removed, and the file is listed

## Metadata

The picture is the truth. The header is only what somebody wrote down.

| Field | Right is | Missing or wrong |
|---|---|---|
| Title | `Film (2001)` / `Series - S01E02 - Name` | Release names, sites, nothing at all |
| Tags | Year, TMDB, IMDb, TVDB, by Matroska's official names | Everything else |
| Audio language | Set | None |
| Original flag, default flag | On for the original track | |
| Colour (primaries, transfer, matrix) | The same as in the picture | None, or something else than the picture |
| Mastering display, light level | Written when the picture carries them | HDR10 without them in the header |
| Dolby Vision | Announced by the file | In the picture only |
| Track sizes | Per track | Added whenever the file is rewritten anyway |
| Name of the video track | None | Any |
| Names of sound tracks | Muxarr's business | Sites, release names and signatures are cleared |

Without colour information in the picture: 8-bit is SDR (BT.709, or BT.601 below HD). 10-bit up to 1080p is SDR unless the release name says
HDR. **10-bit 4K without any information is not guessed.** It is shown as something that can't be known. Dolby Vision profile 5 has no name
for its colours, and leaving them empty is right.

HEVC that says "unspecified" in the video stream overrides the header in most players. The colour fields in the stream can be rewritten
(ffmpeg's `hevc_metadata`) without touching a single picture. For HDR that is worth a rewrite of its own, since the colours are shown wrong. For SDR
it goes along when the file is rewritten anyway: it is what every player assumes, and not worth writing a whole file for.

If another program changes a field back twice, Curatorr leaves that field alone in that file.

## The rewrite

Everything that needs a new file is done in one rewrite, with mkvmerge. The new file is made next to the old one and compared:
same video codec, size, bit depth, HDR, Dolby Vision, mastering data and colours; exactly the sound tracks and subtitles that should be left;
same length; chapters still there; not smaller than what was removed explains; and it plays at four places. Only then does it take the old
one's place. **Two files in a row that fail pause everything.**

If a subtitle has been missing for more than a month, the rest is done anyway and the embedded subtitles stay.

Radarr treats an MP4 that became an MKV as a new file: it forgets the release, may stop monitoring, and deletes the subtitle files. Curatorr
puts all three back.

## Broken files

1. A quick look: does it open, is there picture at four places, is the end there
2. Only if that fails: the whole file is read and decoded
3. **Broken** means that it ends early, or has errors all the way through. A small damaged part is not broken: the
   file isn't rewritten, since that would lose the part, and you are asked
4. Radarr/Sonarr is asked what else there is. Reasons that are only about the current file are ignored, every other reason counts,
   required freeleech too
5. If something is allowed: the file is removed through Radarr/Sonarr, the release is blocked, and Radarr/Sonarr searches by its own rules
6. If nothing is: the file stays, and is listed
7. What was monitored stays monitored, also when Radarr/Sonarr is set to stop monitoring deleted files

At most 3 a day, and the same title at most once a month.

## Could be better

Files that work are never replaced on their own, and never ask. They are on a list of their own: Dolby Vision without HDR10 underneath, no sound in the
original language, old codecs, sound formats you don't want, far too little data for the resolution, very thin sound, wrong length, a few picture errors.

*Get another copy* has Radarr/Sonarr fetch the best release its rules allow. **The old file stays until the new one is downloaded.**

*It's fine* says yes to that one thing. Something else wrong with the same file is still seen.

## Preview

Reads files and writes down what would be done. The only thing it does is to copy the subtitle files next to your films to the archive, so they
are safe even if a file is replaced before Curatorr gets to it. The overview adds up what automatic would do with everything read so far. Before a file has been read, the overview counts what Radarr, Sonarr and Bazarr say.

## Plex

Films and series are compared by the file itself.

- Plex has another id than Radarr/Sonarr: Plex gets Radarr's/Sonarr's, and it is checked that it took. Otherwise the old match comes back
- The file's length fits Plex's choice but not Radarr's film: you decide
- An edition, or a title that also holds a file Radarr doesn't have: left alone
- Only in Plex: left alone
- Libraries you don't choose: left alone altogether, their files too
