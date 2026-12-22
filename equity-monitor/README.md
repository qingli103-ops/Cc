# Equity monitor feed

Builds the saved prices the equity monitor page opens on, so the page never waits for a live connector.
Python standard library only. Data: Yahoo Finance, delayed; S&P 500 members from `datasets/s-and-p-500-companies`.

```bash
python3 equity-monitor/refresh_feed.py --prev PREV --out OUT --mode full
```

| Mode | When | Requests | What |
| --- | --- | --- | --- |
| `quick` | during market hours | about 70 | prices, breadth, market headlines, today's 5-minute bars for the main tickers |
| `full` | once a day after the close | about 400 | the above plus every chart ticker's daily bars and 20 sessions of 5-minute bars |

`PREV` holds what the page stores now, saved as `snap__latest.json` (required: it lists the symbols),
`feed__extra.json` and `feed__today.json`. Instead of `--prev`, pass the page's collections as downloaded files:
`--saved snap=PATH feed=PATH dash=PATH user=PATH`; `dash` and `user` add the tickers on the watchlist and in the portfolio.
Each path is one file of `{id, data, version}` lines or a folder of `ID.json` documents.
`--symbols NYSE:BA,NASDAQ:AMD` adds others by hand.

## Upload

```bash
python3 equity-monitor/upload_list.py --out OUT --saved snap=PATH feed=PATH --batch 1
```

It prints one batch of writes, each with the version it replaces, or says why nothing should go up: the market has not
traded today, or too few prices came back. A full run also needs `feed5m=PATH snapbars=PATH`.
Folders carry no versions: give them as `--versions snap/latest=5 feed/extra=3` instead. `--writes` prints the list for
the ArtifactData tool's `batch` action.

## When the source limits requests

It limits by network address, so refusals come and go. One request goes out at a time; a refusal pauses
the run, longer each time, until one gets through. Answers are cached in `OUT/cache`: run the same command again
to pick up where it stopped. Whatever is still missing after `--minutes` keeps its last good value, and the
closing summary names it under `kept_last_good`.

## Test

```bash
python3 equity-monitor/test_feed.py
```
