# Portfolio Tracker

Self-hosted replacement for the "Assets PNL" Google Sheet: portfolio value and performance across brokers,
a financial-freedom calculator, expenses that grow with Austrian inflation, and a helper for the E1kv tax return.
Runs as one Docker container (FastAPI + SQLite) and is made for TrueNAS SCALE.

## Features (v0.1)

| Area | Status |
| --- | --- |
| Dashboard (net worth, freedom level/date, allocation, brokers, value history) | ✅ |
| Freedom calculator with scenarios (Base, Conservative, Save €500/mo, Crash −30%) | ✅ matches the sheet's *Financial Projection* (51 %, 2037) |
| Import: Flatex depot CSV, Flatex account CSV | ✅ |
| Import: the sheet's generic format (*IMPORT Transactions* / *IMPORT Bitpanda* tabs) | ✅ use it to migrate your history |
| Import: Bitpanda history CSV | ⚠️ written from the documented layout, untested with a real file |
| Import: Trade Republic CSV | ❌ needs a sample export |
| Bitpanda API sync, live prices (Yahoo / L&S) | 🔜 next |
| Yearly report, monthly returns heatmap, E1kv helper | ✅ (needs transactions with realised P&L for gains) |
| Expenses with inflation projection | ✅ API; editing UI next |

## Deploy on TrueNAS SCALE (24.10 or newer)

1. **Dataset**: Datasets → Add Dataset, e.g. `tank/apps/portfolio-tracker`. Give user `apps` (uid 568) read/write.
2. **Pulling the image**: GitHub Actions publishes `ghcr.io/pringsen/portfolio-tracker:latest` on every push to `main`.
   While the repository is private, the image is private too. Either
   - make the package public: GitHub → your profile → Packages → portfolio-tracker → Package settings → Change visibility, or
   - keep it private and add a registry login on TrueNAS: Apps → Configuration → Manage Container Image Registries →
     Add, registry `ghcr.io`, user `pringsen`, password = a GitHub token with `read:packages`.
3. **Install**: Apps → Discover Apps → ⋮ → *Install via YAML*. Paste [`deploy/truenas-compose.yaml`](deploy/truenas-compose.yaml)
   and change the host path to your dataset.
4. Open `http://<truenas-ip>:8080`.
5. **Updates**: push to `main`, wait for the Action, then in TrueNAS Apps → portfolio-tracker → *Update* (or *Pull image* and restart).

Backups: everything is in `<dataset>/portfolio.db`. Snapshot the dataset like any other.

## Migrating from the Google Sheet

1. Download the *IMPORT Transactions* and *IMPORT Bitpanda* tabs as CSV (File → Download → CSV).
2. Download the raw Flatex depot and account CSVs (or the *IMPORT Flatex* tabs).
3. Upload each file in the **Import** box. Re-uploading is safe: rows are de-duplicated by the broker's transaction id.
4. Set your assumptions once:
   ```bash
   curl -X PUT http://<nas>:8080/api/settings -H 'content-type: application/json' \
     -d '{"inflation":"0.0333","expected_return":"0.10","tax_on_yield":"0.257","birth_year":"1984","pension_start_year":"2044","pension_monthly_net":"2746.35"}'
   ```
5. Add expenses with `POST /api/expenses` (`position, category, cost_eur, frequency M|Y, share 0..1, stage`).
   API docs: `http://<nas>:8080/docs`.

## Develop

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
SEED_DEMO=true uvicorn app.main:app --reload --port 8080   # demo data on an empty DB
pytest
```

Or `docker compose up --build`.

### Layout

```
app/
  main.py          API routes, snapshot loop, static frontend
  models.py        brokers, assets, transactions, snapshots, expenses, settings
  freedom.py       financial-freedom simulation (pure function, tested against the sheet)
  portfolio.py     holdings, valuation, yearly report, monthly returns
  importers/       broker CSV parsers, detected by header
  static/          dashboard (plain HTML/CSS/JS, no build step)
deploy/            TrueNAS "Install via YAML" file
```

### Freedom model

Freedom is reached in the first year where
`assets × expected_return × (1 − tax_on_yield) ≥ yearly spending × (1 + inflation)^t − pension`.
Assets grow by `expected_return` plus `monthly_savings × 12` each year. This is the same model as the sheet's
*Financial Projection* tab, so the base case reproduces its 51 % / 2037 result.

*Not tax advice. The E1kv helper sums what your brokers report; check it against their annual tax statements.*
