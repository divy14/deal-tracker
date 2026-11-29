# Deal Tracker

A personal iPhone web app for following Indian private-market deals: funding rounds, M&A, who led them, who advised, and the IPO pipeline, plus daily reads from The Daily Brief by Zerodha and tvsweekly.

Everything runs free on GitHub: Pages hosts the app, and a scheduled Action refreshes the data three times a day.

## How it works

- `scripts/fetch.py` pulls free RSS feeds (Entrackr, Inc42, YourStory, Google News searches, two Substack newsletters) and SEBI's draft offer documents page. It reads deals out of headlines with simple rules ("X raises $40 Mn Series B led by Y") and writes `data/*.json`. Standard library only.
- `.github/workflows/update.yml` runs the script about every 2 hours (5:47 AM to 11:47 PM IST) and commits the new data.
- `index.html` is the whole app. It reads `data/*.json`. Your watchlist, notes, saved screens and hidden sources stay on your phone (local storage).

## One-time setup

1. Push this folder to `divy14/deal-tracker` (public).
2. Repo **Settings → Pages**: Source **Deploy from a branch**, Branch **main**, folder **/ (root)**, Save.
3. Repo **Settings → Actions → General → Workflow permissions**: choose **Read and write permissions**, Save.
4. **Actions** tab → **Update deals** → **Run workflow** to fill the data right away.
5. On your iPhone, open `https://divy14.github.io/deal-tracker/` in Safari → Share → **Add to Home Screen**.

## Tuning

- Add or remove feeds in `SOURCES` at the top of `scripts/fetch.py`.
- Sector keywords live in `SECTORS`; the INR-to-USD rate for filtering is `INR_PER_USD`.
- Run locally: `python3 scripts/fetch.py` (needs internet).

## Known limits (v1)

- Rules read headlines, so lead investors and advisors only appear when the headline or summary names them. An AI parsing step can be added later.
- Google News scheduled runs are sometimes delayed by GitHub by a few minutes.
- X/Twitter (paid API) and Inshorts (no official API) are not included yet.
