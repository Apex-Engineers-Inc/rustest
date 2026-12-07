# Terminal recordings

The recordings the documentation site plays. Every one of them is a real run: the process
is spawned, its output is captured as it arrives, and the arrival times become the
playback timing. Nothing here is a transcript.

```bash
poe demos               # re-record every scene
poe demos failure       # or just one
```

## How a scene is put together

`scenes.toml` declares each one, and so does any `scenes/<page>.toml` beside it (one file per
documentation page, read after `scenes.toml` in name order):

| Key | What it does |
|---|---|
| `name` | The output file, `demos/<name>.termshow`, and the `file=` a page passes |
| `title` | The label above the player |
| `cols` | Terminal width. The recorder exports it as `COLUMNS`, so the run really is that wide |
| `commands` | The commands to run, in order, in one session |
| `files` | Written into a throwaway project before the commands run |
| `dir` | The directory name that project gets. It shows up in tracebacks, so it is worth choosing |
| `cwd` | `"."` to run in this repository instead of a throwaway project |

The scene files live in `scenes.toml` rather than in the tree because one of them fails on
purpose, and a `test_*.py` that is meant to fail is a trap for anyone who points a runner
at the repository root.

## What is real and what is drawn

The program output is real, down to the order the two streams interleave. rustest writes
its display to stdout and the summary to stderr, and the recorder merges them the way a
terminal does rather than concatenating one after the other.

Each `rustest` command runs through `scripts/_demo_terminal.py`: the real CLI, told that
stdout is a terminal, with `rich` writing 16-colour escape sequences into the pipe. That is
what makes the recording show the spinner, the bar redrawing in place and the coloured
`✓`/`✗` lines a user sees, and not the pytest-format lines a pipe gets. The player's terminal
emulator replays the cursor movements, and the recorder merges writes less than 80 ms apart
into one event. OSC 8 links (the clickable `test_math.py:3`) are in the file but are not
rendered as links on the page. Paths in a recording are
those of the machine that recorded it (`C:/tmp/shop` on Windows), which is why scenes pick a
short `dir`.

Two things are drawn, because there is no shell in the loop to produce them: the `$`
prompt, and the keystrokes of the command being typed. Everything after the newline came
from the process.

## Playing one on a page

```markdown
{{< termshow file="quickstart" autoplay="false" loop="false" >}}
```

`autoplay="false"` does not mean the recording sits there waiting to be clicked. A small
IntersectionObserver in `site/static/site.js` starts each player as it scrolls into view, which
is what the player's own `autoplay` cannot do: that one fires at page init, so a
five-second recording below the fold has finished before anyone reaches it.

At build time `scripts/build_site.py` converts each `.termshow` to an asciicast v2 file
(`casts/<name>.cast`), writes the colour theme into the cast's header, and replaces the
shortcode with an [asciinema-player](https://github.com/asciinema/asciinema-player) element.
The player is vendored in `site/static/vendor/` (v3.19.0, Apache-2.0), so playback needs no
network. This directory only supplies the recordings.

## Re-recording

Timings change on every run, so a re-record always produces a diff even when the output is
identical. Re-record when the output itself changes, not on a schedule.
