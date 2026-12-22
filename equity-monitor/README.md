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

`PREV` holds what the page stores now, saved as `snap__latest.json` (required: it lists the symbols) and
`feed__extra.json` and `feed__today.json`. Add watchlist or portfolio tickers with `--symbols NYSE:BA,NASDAQ:AMD`.

`OUT/manifest.json` lists the documents to upload, already split into batches: `path` is where each one
goes, `file` is its name in `OUT`. Write each with the version you last read.

## When the source limits requests

It limits by network address, so refusals come and go. One request goes out at a time; a refusal pauses
the run, longer each time, until one gets through. Answers are cached in `OUT/cache`: run the same command again
to pick up where it stopped. Whatever is still missing after `--minutes` keeps its last good value, and the
closing summary names it under `kept_last_good`.

## Test

```bash
python3 equity-monitor/test_feed.py
```
