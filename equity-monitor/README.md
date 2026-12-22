# Equity monitor feed

Builds the closing prices the equity monitor page opens on: one run after each US close, no live connector.
Python standard library only. Data: Yahoo Finance; S&P 500 members from `datasets/s-and-p-500-companies`.

```bash
python3 equity-monitor/refresh_feed.py --out OUT --saved snap=PATH feed=PATH user=PATH
```

`PATH` is a folder of `ID.json` documents, or one file of `{id, data}` lines: what the page stores now. `snap/latest` is
required, since it lists the symbols; `user` adds the tickers on the watchlist and in the portfolio.

A run asks for about 90 answers and writes four documents, 600 to 700 KB in all:

| Document | What |
| --- | --- |
| `snap/latest` | quotes and technical columns, index bars, breadth |
| `feed/extra` | breadth, headlines, exchange of each ticker |
| `feed/days` | the sessions since each ticker's history was last rebuilt, and which `packs` document holds it |
| `packs/NN` | two years of daily bars for twelve tickers; one of these a night is rebuilt, in turn |

A split or a new ticker has its history rebuilt the same night. Only finished sessions count: a run while the market is
open stops at the day before.

## Upload

```bash
python3 equity-monitor/upload_list.py --out OUT --versions snap/latest=5 feed/extra=3 feed/days=7 packs/00=2
```

It prints the writes for the ArtifactData tool's `batch` action, each with the version it replaces, or says why nothing
should go up: no new session, or too few prices came back.

## When the source limits requests

It limits by network address, so refusals come and go. One request goes out at a time; a refusal pauses
the run, longer each time, until one gets through. Answers are cached in `OUT/cache`: run the same command again
to pick up where it stopped. Whatever is still missing after `--minutes` keeps its last good value, and the
closing summary names it under `kept_last_good`.

## Test

```bash
python3 equity-monitor/test_feed.py
```
