# Portfolio Tracker

Self-hosted replacement for the "Assets PNL" Google Sheet: portfolio value and performance across brokers,
a projection of your financial independence, expenses that grow with Austrian inflation, and a helper for the E1kv tax return.
Runs as one Docker container (FastAPI + SQLite) and is made for TrueNAS SCALE.

## Features (v0.1)

| Area | Status |
| --- | --- |
| [Portfolio, Performance, Expenses and Projection](#portfolio-performance-expenses-and-projection), with every term explained on tap | ✅ |
| [Tax return](#tax-return): the number for every field of the Austrian form E 1kv | ✅ (compare with your brokers' tax reports) |
| [Financial independence](#financial-independence) with scenarios | ✅ no longer the sheet's model, which left out inflation |
| [Time-weighted and money-weighted return, volatility, maximum drawdown, Sharpe ratio](#returns-and-risk) | ✅ risk needs 12 months of stored prices |
| Import: Flatex depot CSV, Flatex account CSV | ✅ checked against real exports; fee and KESt on sales are an [estimated split](#flatex-files) |
| Import: the sheet's generic format (*IMPORT Transactions* / *IMPORT Bitpanda* tabs) | ✅ use it to migrate your history |
| Import: Bitpanda history CSV | ⚠️ written from the documented layout, untested with a real file |
| Import: Trade Republic transaction export (CSV) | ⚠️ written from published descriptions of the format, untested with a real file |
| Integrations: add Bitpanda (API key), Trade Republic and Flatex (CSV), see their status | ✅ |
| Bitcoin and Ethereum wallets, read from the blockchain (BTC and ETH, no tokens) | ✅ Bitcoin, checked against mempool.space; ⚠️ Ethereum history tested with mocked responses only |
| Bitpanda API sync (transactions + prices, every 6 h and on demand) | ✅ new public API, tested against mocked responses |
| [Prices](#prices): coins every minute (Kraken), ETFs and stocks about 15 minutes after a trade (Xetra) | ✅ checked against both live services |
| [Choose the price feed](#choosing-a-feed) of an asset: Lang & Schwarz (with search), Kraken, Xetra, Bitpanda or by hand, with a backup | ✅ checked against the live services outside trading hours only |
| [All transactions](#transactions) in one list, to search, correct, delete and restore | ✅ |
| [Performance per asset](#performance-per-asset) over 1 month to 1 year and since the start, wherever it is held | ✅ needs a price history |
| [Settings per asset](#settings-of-an-asset): name, class, price feed, expected return, show it under another asset | ✅ |
| [Physical assets](#physical-assets): gold coins at the gold price, and depreciating assets | ✅ gold price checked against the live service |
| [Price history](#price-history) of every holding, stored daily, with import of older prices | ✅ Kraken history checked live; import checked with real Lang & Schwarz files |
| [Charts](#charts): candles, zoom, indicators, drawings, your trades, comparison in percent | ✅ Kraken and Lang & Schwarz checked live; candles of a full trading day at Lang & Schwarz not yet |
| [Original documents](#original-documents): imported files and your own PDFs, stored unchanged as evidence | ✅ |
| [Real spending](#real-spending) from Erste Bank (George) and Trade Republic files, next to your planned expenses | ⚠️ written from published descriptions of the files, untested with real ones |
| Yearly report, monthly returns heatmap | ✅ (needs transactions with realised P&L for gains) |
| Expenses with history, compared with Austrian inflation, and a stress test | ✅ |
| Sign in with Google, each account has its own portfolio | ✅ |
| Claude connector (MCP server), read-only | ✅ |

## Deploy on TrueNAS SCALE (24.10 or newer)

1. **Dataset**: Datasets → Add Dataset, e.g. `tank/apps/portfolio-tracker`. Give user `apps` (uid 568) read/write.
2. **Pulling the image**: GitHub Actions publishes `ghcr.io/pringsen/portfolio-tracker:latest` on every push to `main`.
   While the repository is private, the image is private too. Either
   - make the package public: GitHub → your profile → Packages → portfolio-tracker → Package settings → Change visibility, or
   - keep it private and add a registry login on TrueNAS: Apps → Configuration → Manage Container Image Registries →
     Add, registry `ghcr.io`, user `pringsen`, password = a GitHub token with `read:packages`.
3. **Install**: Apps → Discover Apps → ⋮ → *Install via YAML*. Paste [`deploy/truenas-compose.yaml`](deploy/truenas-compose.yaml)
   and change the host path to your dataset.
4. Set up [Sign in with Google](#sign-in-with-google) (required), then open `https://<your-domain>`.
5. **Updates**: push to `main`, wait for the Action, then in TrueNAS Apps → portfolio-tracker → *Update* (or *Pull image* and restart).

Backups: everything is in `<dataset>/portfolio.db` (plus `session_secret`). Snapshot the dataset like any other. While the app runs, the latest
changes can still be in `portfolio.db-wal` next to it (SQLite's write-ahead log), so don't copy `portfolio.db` alone: take a snapshot, or stop the app first.
The dataset must be on the NAS itself, not on a network share.

## Sign in with Google

Sign-in is mandatory: everyone signs in with their Google account and sees only their own brokers, transactions,
expenses, settings and Bitpanda key. Until `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET` and `ALLOWED_EMAILS` (or
`OWNER_EMAIL`) are set, nobody can get in: the sign-in page lists what is missing and the API answers 503.

Google only sends people back to an **HTTPS address with a real domain name** (or `localhost`); `http://192.168.x.x:8080`
is refused. So put the app behind HTTPS first, for example with Nginx Proxy Manager or Caddy on the NAS and your own domain,
a Cloudflare Tunnel, or Tailscale (`tailscale serve` gives you `https://<nas>.<tailnet>.ts.net`).

1. [Google Cloud Console](https://console.cloud.google.com/) → create a project (e.g. "Portfolio Tracker").
2. *APIs & Services → OAuth consent screen* (Google Auth Platform → Branding/Audience): user type **External**, app name,
   your email. Under *Audience* keep it in **Testing** and add every Google account that should use the app as a
   test user. That's enough for a private app; no verification is needed for the `openid email profile` scopes.
3. *Clients → Create client* → **Web application**. Authorised redirect URI: `https://<your-domain>/auth/callback`.
   Copy the client ID and secret.
4. Add to the container's environment and restart:

   | Variable | Example | Meaning |
   | --- | --- | --- |
   | `GOOGLE_CLIENT_ID` | `1234-abc.apps.googleusercontent.com` | required |
   | `GOOGLE_CLIENT_SECRET` | `GOCSPX-…` | required |
   | `PUBLIC_URL` | `https://portfolio.example.com` | the address you open; the redirect URI is built from it |
   | `ALLOWED_EMAILS` | `you@gmail.com,partner@gmail.com` | required (or `OWNER_EMAIL`): who may sign in; `*` lets any Google account create its own (empty) portfolio |
   | `OWNER_EMAIL` | `you@gmail.com` | owner account: gets the data from before sign-in existed and may use `BITPANDA_API_KEY` (if unset: the first person to sign in); always allowed in |
   | `SESSION_SECRET` | 40+ random characters | optional; signs the login cookie. If unset, one is generated in the data folder |

People stay signed in for 30 days. Removing an address from `ALLOWED_EMAILS` signs it out on its next request.

**Upgrading an existing install**: set the variables above before you update, or nobody can get in until you do.
On the first start of this version, the database is converted once: all existing data
is moved to an "owner" account, which the `OWNER_EMAIL` account takes over at its first sign-in. Snapshot the dataset
before updating, as with any upgrade. `BITPANDA_API_KEY` from the environment is used for the owner only; everyone else
adds their own key on the Accounts page.

## Integrations

The **Accounts** page lists what is connected, with a status for each: *Active*, *Not working* (with the reason),
*Not tested yet* or *Waiting for first file*. **Add integration** asks for what the chosen broker needs:

| Broker | Connected by | Notes |
| --- | --- | --- |
| Bitpanda | API key | tested before it is saved, then syncs by itself |
| Trade Republic | CSV: app → profile → Account statements → Transaction export | no API for private customers |
| Flatex | CSV: Depotumsätze and Kontoumsätze | no API for private customers |
| Bitcoin wallet | extended public key (xpub, ypub, zpub) or address | see [Wallets](#wallets) |
| Ethereum wallet | address and a free Etherscan API key | see [Wallets](#wallets) |

Uploading an overlapping period again is safe. Removing an integration keeps the transactions it brought in.
Rows of a Trade Republic export that the app doesn't know (e.g. stock splits) are left out and named in the result.

## Wallets

Add as many wallets as you like. The app only takes public addresses and refuses anything that looks like a private key or
recovery phrase. Wallets sync with each snapshot (every 6 h) and on demand; only confirmed transactions count.

- **Bitcoin.** Most wallets use a new address for every payment, so give the *extended public key* of the account. The app derives
  the addresses itself (legacy, SegWit and Taproot) until 20 in a row are unused. Multi-signature keys are not supported.
- **Ethereum.** ETH on the main network, including ETH moved by contracts and staking withdrawals to the address. **Tokens (ERC-20,
  e.g. USDC, stETH) and other networks (Base, Arbitrum, …) are not counted.**
- **Coins from Bitpanda or another wallet of yours** are recognised by coin, quantity (up to 1 % less) and day (up to 5 days later).
  Their cost moves along, so a transfer is no gain. Bitpanda already books them out, so nothing counts twice.
- **Bitcoin that was collected first.** If an arrival matches no withdrawal, the app looks up the payments that funded it, one step back,
  and matches those. So coins that you sent to another wallet years ago and later moved on in one go are found again. It gives up if the
  arrival collected more than 50 payments, or if a part of the money went to someone else.
- **Other coins that arrive** get their market value on that day as cost, because the blockchain doesn't know what you paid. For the tax
  cost they count as bought for nothing, see [Tax basis](#tax-basis).
- **Coins that leave** to anyone else, and network fees, reduce the holding. No sale price is recorded.
- Adding a wallet raises the portfolio value on that day, so that month's return in the report is too high.
- **Removing** a wallet also removes the transactions read from the blockchain.

Who learns what: [mempool.space](https://mempool.space) sees your Bitcoin addresses (never the extended key),
[Etherscan](https://etherscan.io) your Ethereum address, and Kraken only that someone asks for BTC and ETH prices. To keep Bitcoin
addresses to yourself, set `BITCOIN_API_URL` to your own server with an Esplora-compatible API, e.g. `http://umbrel.local:3006/api`
for a self-hosted mempool.

## Transactions

**Transactions** lists everything that was imported, synced or entered. Pick a row to correct or delete it. Before you save, the app
shows what the change does to your cash, holdings and net worth.

- **Your edits stay.** Later imports and syncs don't overwrite a field you changed. *Put these values back* undoes all edits of a transaction.
- **Deleted stays deleted**, also if the same file is imported again. *Show → Deleted* lists what you deleted and can bring it back.
  Notes about where coins went or came from are not kept.
- **Flatex orders** keep their type and broker, because their cash is booked in the account file. Correcting an amount, fee or tax stops the
  app from working out fee and tax of that order. Changing the amount doesn't change the cash. Deleting the trade also removes its cash booking.
- **Wallets**: day, coin and quantity are fixed, because they come from the blockchain. Removing the wallet also forgets its deletions.
- Fund rebookings can only be viewed. [Physical assets](#physical-assets) are changed on the Portfolio page.

## Prices

Prices update by themselves, without a key or account. The holdings table shows when each price is from and its source; a price that
is unusually old is marked red (coins: over an hour, everything else: over five days).

| What | Source | How often |
| --- | --- | --- |
| Coins that Kraken trades in EUR | [Kraken](https://www.kraken.com) ticker | every minute |
| ETFs, stocks and ETPs, by ISIN | [Deutsche Börse's delayed Xetra trades](https://mds.deutsche-boerse.com/mds-en/real-time-data/Delayed-data) | every 5 minutes from 8:00 to 22:00, trades are 15 minutes old |
| Assets you map to Lang & Schwarz | the price at [ls-tc.de](https://www.ls-tc.de) | every 5 minutes on weekdays from 7:20 to 23:10, otherwise every hour |
| Other assets at Bitpanda | Bitpanda's own valuation | with each sync (every 6 h) |
| Everything else | your last trade | with each import |

- An ETF that rarely trades keeps the price of its last trade, which can be hours old. Only trades in EUR count.
- After the first start it can take up to an hour and a half until every ETF has its latest price: the app looks through the files slowly.
- **If a source fails or blocks the app**, the last price stays, with its time. The app tries again later, waiting longer after each
  failure (up to 1 hour for Kraken, 6 hours for Xetra and Lang & Schwarz).
- `PUT /api/assets/{symbol}/price` sets a price by hand. For an asset with a source, the next update replaces it, unless you chose *By hand* as its feed.
- Kraken sees which coins someone asks about, not how many. Deutsche Börse sees nothing about your holdings: its files hold every trade.
- Deutsche Börse's data is free [as long as you don't commercialise it](https://mfs.deutsche-boerse.com/DETR-posttrade).
- `LIVE_PRICES=false` on the container turns all of these sources off, except Bitpanda's sync.

### Choosing a feed

Until you choose, every source above may set a price and the newest wins. To choose, open an asset in the holdings table, then
**Settings → Change price feed**. The dialog shows what each feed has for it. From then on only that feed sets the price.

- **Lang & Schwarz** is looked up by ISIN; you can also search by name, ISIN or WKN and pick the instrument. If its ISIN is another
  one and its prices are far from those the app knows, the app asks before using it. Choosing it also fills the price history.
- **Backup**: a second feed that steps in when the price is more than a day older than what the backup has. The first feed takes over
  again with its next price.
- **By hand** stays until you change it. Trades and syncs don't replace it.
- Lang & Schwarz sees the ISIN or name you search for and which instruments are asked for, not how many you hold. The app uses the
  undocumented interface behind its website, which can change at any time. The site's terms ask for consent before their data is stored
  in a database, and the app stores it for every asset mapped to this feed.

## Portfolio, Performance, Expenses and Projection

The app uses official financial terms. Tap a term with a dotted line to read what it means, its German name, the formula and your own figures.

- **Portfolio** opens first. On the left are your positions, folded into asset classes with their value and share; **Show** chooses the second
  figure (total gain, weight, cost basis, deferred tax, or the return or gain of 1 month to 1 year). Pick a position and its performance, price,
  tax and settings open beside the list; its address (`/?asset=BTC`) can be bookmarked. Pick **Everything** for the **timeline**: one sentence says
  what you had, have or would have, and the slider moves it through the past and the plan. Future values are the middle of the possible
  futures, after tax and in today's money. Custodians and capital gains tax follow below.
- **Performance**: net worth and net contributed capital since inception, returns by period and calendar year, the contribution of each position
  (closed ones included), risk, unreconciled crypto transfers, and each year in detail. **Print or save as PDF** makes an investment report of it,
  with your positions and the projection added.
- **Expenses**: what your life costs against inflation, by needs, wants and fun, see [Expenses](#expenses).
- **Projection**: your scenario (when you want to be free, how markets do, what you spend), the years in which your needs, wants and everything are paid,
  your freedom level with its range, a sensitivity analysis and a check against what you really earned.
  **Stress test** on the same page uses the same cuts and shows how long your money lasts without income.
- **Tax return**: the numbers for the Austrian form E 1kv, see [Tax return](#tax-return).
- **Accounts**: brokers and wallets, syncs, uploads, and the name and tax setting of each broker. **Settings** is behind your initial in the menu.

The past is rebuilt from your transactions. *Net contributed capital* is what was paid into a broker whose cash account the app knows (Flatex, Bitpanda), and what you
paid for assets elsewhere. On days without a stored price, and for assets you sold long ago, the app draws a line between the nearest prices
it knows, those of your own trades included. So older values are estimates; importing [prices](#price-history) makes them better.

What a swap between two coins at Bitpanda costs counts in the gain of the coin you received: the coins you gave away are valued before the fee,
the others after it. If the EUR balance that Bitpanda reports is a little lower than the bookings add up to (by at most 0.2% of what was traded),
the rest is a cost too, dated as early as the balance allows. A larger difference, or a higher balance, counts as money paid out or in.

## Returns and risk

- **Time-weighted return (TWR)** cuts the time at every payment and multiplies the growth in between, so it doesn't depend on when you paid in.
  Money paid in counts from the start of its day, money taken out until the end of it. Compare this one with an index.
- **Money-weighted return (IRR)** is the yearly rate at which your payments grow into today's net worth.
- Both are of the whole net worth, loans and physical assets included, after costs and tax paid, before deferred tax. Only periods of more than
  a year are annualised.
- **Volatility** is the standard deviation of the monthly time-weighted returns × √12. **Maximum drawdown** is the largest fall between two month
  ends. The **Sharpe ratio** is the average return above the risk-free rate (in the settings, 2 % at first) ÷ volatility.
- These three only use month ends for which at least 90 % of the investments have a stored price within a week, and need 12 monthly returns.
  Estimated prices lie on a line and would make the risk look too small. Assets without a market, like a flat, don't count towards the 90 %.

## Tax return

The page gives you the number for every field of form E 1kv (income from capital), per year and broker. Salary, deductions and other forms are not
part of it. Field numbers are those of the forms for 2024 and 2025; check them when a new form comes out.

1. **Broker reports.** For income since 2025, brokers in Austria provide a tax report (Steuerreporting) on request, by 31 March of the next year.
   Type in its totals. They replace what the app worked out for that broker, and the page shows where the two differ.
2. **Two questions** about what the app can't know: sales elsewhere, and family allowance received for you.
3. **Copy the numbers** to FinanzOnline and mark the year as filed.

Tap a line to see the sales, payments and tax bookings behind it. How the app works them out:

- **Kind of security.** Gains on certificates, ETCs and ETPs belong in the fields for derivatives. The app guesses the kind from name, class and
  ISIN. You can correct it behind each field.
- **Deemed distributions** (ausschüttungsgleiche Erträge): Flatex only books the tax, so the income is that tax ÷ 27.5 %, plus the losses Flatex
  had already offset by then.
- **Distributions** are booked after tax, and only part of them may be taxed. Enter the KESt your broker withheld in the year (Flatex shows it under
  *Steuerbuchungen*), and the app works out the taxed part.
- **Order fees** count for coins, not for securities.
- **Crypto losses** are kept apart from securities by brokers, so only the tax return offsets them.
- **Income without KESt** goes to its own fields. Above €22 a year it has to be declared. Foreign tax counts up to 15 % of the payment.

It is an estimate to prepare the return, not tax advice.

### Year-end tax planner

For the current year, the page also shows what a sale before 31 December would do to the tax. Losses only lower the tax of the same calendar
year and expire after that.

- **Income left to tax:** it lists your positions at a loss and proposes the fewest sales that bring the tax to zero. Move the slider to try
  another amount, also for several positions. Nothing is saved and nothing is sold.
- **Losses left over:** it lists your positions with a gain instead, and how much gain you can take without tax.
- **What counts** is the tax basis, not the cost basis. Coins bought until February 2021 leave an account first and change nothing. Foreign tax is
  credited but not paid back, so a loss is of no use for that part.
- **How the money comes back:** a broker offsets losses only within its own accounts, and coins apart from securities. The rest needs the tax return.
- **Not included:** order fees, and whether your broker counts the day of the trade or of the settlement. Buying the same thing back right away
  only to save tax can be questioned by the tax office.

## Original documents

If the tax office asks (Ergänzungsersuchen), what counts are the original documents, not the app's figures. So the app keeps them:

- **Imported files** are stored byte for byte with every import, for the years they cover. Files imported before this version are gone: import them
  again. Bookings that are already there are not added twice, and the file is kept.
- **Your own documents**, such as tax reports, trade confirmations and bank statements, can be added on the Tax return page, per broker and year.
  PDF, CSV, TXT, XLSX, PNG, JPG, EML and ZIP, up to 20 MB each.
- The page says which broker's tax report is still missing. A SHA-256 of each file shows that it is unchanged.
- What the Bitpanda API and the blockchains send is not stored as a document. Export the history from Bitpanda and add it.

They are in `portfolio.db`, so your backup includes them. Keep evidence for at least seven years after the year it belongs to, and for coins after
the sale.

## Tax basis

The cost basis is for performance, so a swap of one coin for another counts as a sale and a purchase at the market price. The tax
office sees that differently. **Capital gains tax (KESt)** shows, for Austria:

- **Swaps** between coins (stablecoins like EURC and USDC included) are no sale since March 2022: the old cost moves to the new coin. The app
  recognises a swap by a sale and a purchase of two coins at one broker, on one day and for almost the same amount.
- **Coins bought until 28 February 2021** are generally free of tax. They have their own cost and leave first. If you swap them, the coins you
  get are new ones that cost what the old ones were worth.
- **Other coins** have a moving average cost per coin and account since 2023; before that, the oldest left first.
- **How the cost is known** is shown for every part of a holding: bought, traced (it came with a transfer), entered by you, reward (no cost) or
  assumed. Assumed means nobody knows where the coins are from: they count as bought for €0 after February 2021, which is the cautious way.
- **Unreconciled crypto transfers** lists what left or arrived without a match. Say that coins were lost, that they are the ones that arrived
  later, or what they had cost. Lost coins lower the return, but they are no loss for the tax.
- **Tax** is 27.5 % of gains minus losses plus dividends of the year. Interest on bank deposits is taxed at 25 %, and losses can't be offset against it. Brokers only offset losses within their own accounts, so some of what they withheld can
  come back with the tax return. If Bitpanda withholds KESt, its API doesn't say how much, so that is not in "withheld".

Sales of coins before March 2022 and fees paid in coins are not calculated. It is an estimate to prepare your tax return, not tax advice.

## Physical assets

*Portfolio → Add a physical asset* (below the list of positions) is for what no broker knows. It counts in the net worth, the past and the groups
of the list.

- **Gold coins** of one ounce. Their price is that of PAXG at Kraken, a token for one ounce of gold, every minute, less what a dealer
  keeps (1 % unless you change it). Kraken has daily prices for about two years and weekly ones since October 2019; between an earlier
  purchase and then, the value is a line. Purchases and sales can be added, changed and removed.
- **Depreciating assets**: straight-line (the same amount each year), declining-balance (a share of what is left), or straight-line to a residual value. The app works out
  the value of every day since the start. If you learn what it is really worth, revalue it: the schedule goes on from there.
- **Tax.** Gold itself is tax-free if you sell it more than a year after buying it (§ 31 EStG). Before that, the gain is taxed as income: the
  app tells you how much it is, but doesn't add it to your tax figures. Coins bought first count as sold first. Wear is no loss for tax.
- **Projection.** Each asset is included or not. Coins are at first; depreciating assets aren't, since nobody lives off the flat they live in.
- Don't also import the same coins or things from the Google Sheet, or they count twice.

## Cash and loans

The net worth, and with it the projection, includes the cash account of Flatex: the sum of all bookings of the Kontoumsätze. A
negative balance is a loan (Lombard loan). If your files don't go back to the start, choose **correct** in the list of brokers and enter the balance of a
statement; bookings after that day are added.

For Bitpanda, each sync takes over the balance of your EUR wallet (other currencies converted to EUR), so money from a sale stays in your net
worth. For other brokers the app doesn't know the cash balance.

Money on these accounts counts as **cash and cash equivalents** in the asset allocation, together with stablecoins such as EURC, and it is part of
the total of its broker. A loan is a liability: it lowers the net worth, but isn't set off against cash and isn't part of the allocation.
For the projection, cash has its own expected return in the settings (0 % until you change it). The loan still counts at the average return of your assets.

## Performance per asset

The list on the Portfolio page has one row per asset, also if you hold it at several brokers or wallets. Pick one to see where its gain comes from
and where you hold it. Positions under €50 share one row in their group.

- **Gain** = value now − value at the start of the period − net purchases + distributions.
- **Return** is money-weighted: it depends on when you bought and sold. Days on which you didn't hold the asset don't count.
  If you held it for more than a year, it is per year. **Price return** is what one unit did.
- Everything is before tax. Order fees are included, account fees and loan interest are not: they belong to no single asset.
- Coins moved between your own accounts are no cash movement, if the app recognises the [transfer](#wallets). Other coins that leave
  or arrive count at the market price of that day, and the result is marked with \* as not reliable. Coins that arrive at a broker without a
  price and are at most 10 % of what was there count as a reward, so as a gain.
- A period needs a price from its start, at most 31 days older (prices set by hand stay valid). If there is none, the list shows "–": choose
  [Lang & Schwarz](#choosing-a-feed) as the feed or [import prices](#price-history).
- The total is for what you hold now. Assets you sold completely are not in it.

### Settings of an asset

Open an asset and choose **Settings**:

- **Name**: imports don't change it.
- **Asset class**: for the allocation. Prices and tax don't depend on it.
- **Show under**: adds an asset to the row of another one, for example a Bitcoin ETP to Bitcoin.
- **Price feed** and **price history**, see below.
- **Expected return per year**: the projection starts with the average of all assets and cash, weighted by value. Assets without their own
  use the one in your settings (stablecoins: the one for cash). On the Projection page you can choose what a past period brought instead, see [Financial independence](#financial-independence).

## Price history

Pick an asset on the Portfolio page and choose **Price** for the chart with your trades and your average cost.
**Open in charts** leads to the [Charts](#charts) page, where all assets can be compared.
The app keeps one price per asset and day in `portfolio.db`, from the first day it runs, also after you sell.

| What | Where the daily price comes from | How far back |
| --- | --- | --- |
| Coins that Kraken trades in EUR | Kraken's closing price (midnight UTC), fetched once a day; missed days are filled in | about 2 years of days, before that one price per week |
| ETFs, stocks and ETPs | the day's last Xetra trade that the app saw | from the first day on; older prices by import |
| Assets mapped to Lang & Schwarz | its daily prices, fetched when you choose it and then once a day | all it has, for ETFs often more than 10 years |
| Everything else | the last price of the day (Bitpanda, trade or set by hand) | from the first day on |

If the app is off for more than a day or two, ETF prices of those days are missing: Deutsche Börse deletes its files. Import them.

**Import prices** (above the holdings table and on the Charts page) takes several files at once and only fills days without a price:

- the daily price history of Lang & Schwarz as JSON (the ISIN is in the file). Only needed for assets that you don't map
  to that [feed](#choosing-a-feed);
- Kraken's downloadable OHLCVT files, the daily one (`…_1440.csv`). Choose the asset;
- any CSV with a header, a date column (*Date*, *Datum*) and a price column in EUR (*Close*, *Price*, *Schlusskurs*, *Kurs*),
  optionally with an *ISIN* or *Symbol* column.

If the prices are far from those the app knows for the same days, it asks before importing. Imported prices can be removed again below the chart.

## Charts

Reached from **Performance → Charts**, or from **Price → Open in charts** of an asset. Scroll or pinch to zoom, drag to move.

- **Bars** per hour, day, week or month, as candles or as a line, on a normal or log scale.
- **Indicators:** moving averages over 50 and 200 bars, Bollinger bands (20, 2), volume, RSI (14) and MACD (12, 26, 9).
- **My trades and my cost:** arrows where you bought and sold, and your average cost.
- **Draw:** a price level, a trend line, or a measurement in percent and days. Saved in `portfolio.db` per asset, so you see them on every device.
- **Compare with:** up to 8 assets in percent since the left edge of the chart.

| What | Candles | Volume |
| --- | --- | --- |
| Coins that Kraken trades in EUR, gold coins | the last 2 years of days, before that weeks, the last 30 days of hours; all are kept from then on | what was traded at Kraken |
| Assets mapped to Lang & Schwarz | from the day the app starts to collect them, made of its quotes per minute | not known |
| Everything else | none, closing prices only | not known |

Where there are no candles, the chart shows the closing prices as a line. Kraken's OHLCVT files, see [Price history](#price-history), also bring
older candles. A week or month is only a candle if all its days are. Hours are in the time zone of your browser, days of coins in UTC.

The page uses [Lightweight Charts™](https://www.tradingview.com/) 5.4.0, Copyright (c) 2026 TradingView, Inc., under the Apache License 2.0. The file is part of the app
(`app/static/lightweight-charts.js`), so nothing is loaded from TradingView. The licence asks for a link to TradingView: that is the logo in the chart.

## Flatex files

Upload both files, in any order. Orders are in both: the Depotumsätze have the trade, the Kontoumsätze what it cost or
brought in cash. The difference is the order fee and, for a sale, also the KESt (or KESt paid back when a loss is offset).

- **Estimated on sales.** Flatex gives fee and KESt of a sale as one amount. The app expects KESt of 27.5 % of the gain, limited
  by losses and the KESt already paid that year, and takes the rest as the fee. The report says how many sales this affects.
- **Fund rebookings** ("Thesaurierung", "Erträgnisausschüttung") book your units out and in again at a new tax cost. They change
  the cost of a holding, not its units, so "unrealized" is the gain as flatex will tax it.
- **Distributions** are recorded as credited, after KESt; the files don't say how much KESt was taken.
- **Securities transferred in or out** ("WP-Einbuchung", "WP-Ausbuchung") count as put in or taken out at their value. They move no cash,
  so they don't change the account balance or loan.
- **Loan interest** (a negative "Zinsabschluss") counts under fees.
- **Missing rows.** A Depotumsätze export can stop at 100 rows. The app names orders that are in only one of the files and
  rebookings that are cut off, after the import and on the Accounts page. Upload a later period to complete them.
- Row types the app doesn't know (e.g. splits) are left out and named in the result.

## Claude (MCP server)

The app is also an [MCP](https://modelcontextprotocol.io) server at `<PUBLIC_URL>/mcp`, so you can ask Claude things like
"how did my portfolio do this year?" or "when am I free if I save €500 more a month?". It needs no extra configuration
beyond [Sign in with Google](#sign-in-with-google) and an `https://` `PUBLIC_URL`. **Settings → Claude** shows the address.

- **Claude website, desktop and phone apps**: Settings → Connectors → add a custom connector, paste the address, press Connect,
  sign in with Google if asked, and press **Allow**.
- **Claude Code**: `claude mcp add --transport http portfolio <PUBLIC_URL>/mcp`, then `/mcp` to sign in.

The website and apps connect from Anthropic's servers, so the address must be reachable **from the internet**: a Cloudflare
Tunnel without Cloudflare Access in front, a public reverse proxy, or `tailscale funnel`. With plain `tailscale serve`, only
Claude Code on a computer in your tailnet can connect. Anthropic connects from `160.79.104.0/21`, if you want to restrict
the paths `/mcp`, `/token`, `/register`, `/revoke` and `/.well-known/` to it in your proxy.

Claude can read the summary, holdings, transactions, value history, year and tax report, the numbers for the tax return, the year-end tax plan, expenses, what you really spend (totals per expense, no single bookings) and the projection.
It can't change anything, and never gets API keys. Whatever it reads becomes part of that Claude conversation. Each person
connects their own account and sees only their own data. End a connection under Settings → Claude; removing someone from
`ALLOWED_EMAILS` ends theirs too. Only Claude and programs on your own computer can ask for access.

## Bitpanda API

The app syncs Bitpanda through its [public API](https://docs.public.bitpanda.com) (`api.public.bitpanda.com`).
The old `api.bitpanda.com/v1` API stops working on 31 January 2027, so this uses the new one.

1. Bitpanda → Account settings → API Keys → create a key with the scopes **transaction** and **balance**
   (nothing with `-write`, the app only reads). Keys last at most a year, so note the expiry date.
2. Open **Accounts → Add integration → Bitpanda** and paste the key. It is tested against Bitpanda first
   (you are told if it is rejected, lacks a scope, or Bitpanda can't be reached), then saved. The key is stored for your
   account only; the browser gets at most its last four characters back. (Alternatively set `BITPANDA_API_KEY` on the container; that key is used for the owner account.)
3. Press **Sync now** there. The first sync reads your whole history; after that the app syncs with each
   snapshot (every 6 h) and only asks for the last few days. `POST /api/bitpanda/sync?full=true` re-reads everything.

How it maps Bitpanda operations: fiat in/out becomes a deposit or withdrawal; an asset coming in is a buy, going out
a sell, valued at the operation's EUR leg (or the trade rate for crypto swaps). Moves between your own wallets
(e.g. into staking) cancel out. Fees taken in a coin (network fees on withdrawals, trading fees paid in BEST until 2022)
are recorded as a fee and reduce the holding. Rewards and staking income come in at zero cost,
after Bitpanda's commission. Prices for held assets are set from
Bitpanda's own valuation in `/v1/portfolio`, and the sync result lists any asset where Bitpanda's balance differs
from what the app computed, including coins Bitpanda no longer lists. Stocks and ETFs are keyed by ISIN, so the same fund at Flatex shares one price.
The EUR balance in your Bitpanda wallet is shown as a [cash account](#cash-and-loans), not as a holding. If Bitpanda has never reported one, it is left out.

Don't import the Bitpanda history CSV *and* sync the API for the same period: the two use different transaction ids,
so the trades would be counted twice. For a clean start, use the API only.

## Migrating from the Google Sheet

1. Download the *IMPORT Transactions* tab (and *IMPORT Bitpanda*, unless you use the Bitpanda API sync) as CSV (File → Download → CSV).
2. Download the raw Flatex depot and account CSVs (or the *IMPORT Flatex* tabs).
3. Upload each file in the **Import** box. Re-uploading is safe: rows are de-duplicated by the broker's transaction id.
4. Set your assumptions (return, inflation, pension, tax rates, birth year) under **Settings → Profile & assumptions**,
   or through `PUT /api/settings`. Brokers can be added, renamed or marked as KESt-withholding on the **Accounts** page.
5. Download the *Costs* tab as CSV and import it on the **Expenses** page. *Nice to have* becomes *Fun*.
   API docs: `http://<nas>:8080/docs`.

## Develop

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
# Sign-in is mandatory, also locally. Google accepts http://localhost: add http://localhost:8080/auth/callback
# as a redirect URI to your OAuth client (or create a separate one for development).
export GOOGLE_CLIENT_ID=... GOOGLE_CLIENT_SECRET=... ALLOWED_EMAILS=you@gmail.com PUBLIC_URL=http://localhost:8080
SEED_DEMO=true uvicorn app.main:app --reload --port 8080   # demo data in each new, empty account
pytest
```

Or `docker compose up --build`.

### Layout

```
app/
  main.py          API routes, snapshot loop, static frontend
  auth.py          Google sign-in (OpenID Connect via Authlib), allow-list, current user
  db.py            engine, per-user query filter, one-time migration to per-user tables
  models.py        users, and per user: brokers, assets, transactions, snapshots, expenses, settings
  expenses.py      living costs with their history, compared with inflation, and the import of a table
  cpi.py           Austrian consumer price index by month
  growth.py        what each asset brought a year, and what the projection expects of it
  freedom.py       financial independence and how long money lasts without income (pure functions)
  prices.py        near-real-time prices from Kraken, Xetra and Lang & Schwarz
  price_choice.py  which feed may set the price of an asset
  price_offers.py  what each feed has for an asset, and saving the choice
  performance.py   gain and return per asset and period
  history.py       the past of the whole portfolio: net worth, both returns, risk
  asset_settings.py name, class, group and expected return of an asset
  price_history.py one price per asset and day, for the charts
  portfolio.py     holdings, valuation, yearly report
  dashboard.py     what the pages start with, kept ready in memory and renewed after every change
  tax_return.py    the numbers for the Austrian tax return (form E 1kv)
  tax_plan.py      what a sale before the end of the year would do to the tax
  documents.py     original files: imported ones and added evidence
  spending.py      what is really spent, sorted into the planned expenses
  importers/       bank.py reads bank files; broker CSV parsers, detected by header; price_file.py reads price histories
  ingest.py        stores parsed transactions, de-duplicated by broker id
  integrations.py  connected brokers and their status
  mcp_server.py    MCP server for Claude: the tools (read-only)
  mcp_auth.py      MCP sign-in (OAuth), approval page, connections
  wallets.py       Bitcoin and Ethereum wallets, read from the blockchain
  bitpanda_api.py  Bitpanda public API sync (operations + portfolio prices)
  static/          dashboard (plain HTML/CSS/JS, no build step)
deploy/            TrueNAS "Install via YAML" file
```

### Expenses

An expense has a priority (need, want or fun), your own share, and dated values: an amount per month, quarter, half-year or year that is valid from a
month on. When something changes, add a value instead of changing the old one, and say if the price changed or if it was your choice. An expense that
ends keeps its history.

    inflation only = first value × price index now ÷ price index at the first value

- **Your own inflation** compares the expenses you have now and had 12 months ago. New and ended ones don't count.
- **Stress test** (on the Projection page): cut each priority by a percentage and let the portfolio fall once. It shows how long the money lasts without any income (the return
  is taxed every year, expenses rise with your assumed inflation, the pension counts once it starts) and when you would be independent if the income goes on.
- **Price index**: the VPI of Statistik Austria from January 2016. The app asks for new months once a day at
  [data.statistik.gv.at](https://data.statistik.gv.at/web/meta.jsp?dataset=OGD_vpi25c18_VPI_2025COICOP18_1) (CC BY 4.0) and sends nothing about you.
  Months that aren't published yet use your assumed inflation, and the page says so. `LIVE_PRICES=false` turns this off, too.

### Real spending

Expenses → **Bank files** takes the CSV of an account at Erste Bank or Sparkasse (George) and the transaction export of Trade Republic, and compares what
you paid with what you planned.

- **George** lets you choose the columns. The app finds them by name, in any order, in German or English. It needs the date, the amount and the partner
  or the booking text. Export each account by itself, with your own IBAN as a column if you have several.
- **Trade Republic**: card payments, transfers and direct debits count. Trades, interest and dividends don't.
- **Every booking counts once**, also if files overlap. The app stores the bookings and not the file.
- **Sorting.** All bookings of a shop go to the same place. Your choice wins and is remembered. Without one the app looks for the name of the expense in
  the booking, then for the kind of shop. If two expenses fit, it leaves the choice to you.
- **Not counted**: money that comes in, transfers to your own name or accounts, and to brokers. A refund lowers what you spent at that shop.
- **Average per month** over the last 12 full months that all your accounts cover. If the period is shorter than a bill's interval, the bill is spread over
  its own interval. An expense without a booking counts as planned, and what isn't sorted yet counts as spent.
- **Your share**: if you share an expense, the app takes your part of what was paid. Say so if the account only pays your part.
- **Use the real numbers** enters them as new values from this month on, which changes the projection. You can undo it right after.

### Financial independence

    real net return     = (1 + expected return × (1 − effective tax rate)) ÷ (1 + inflation) − 1
    capital requirement = yearly expenses ÷ real net return − present value of the pension

You are financially independent in the first year in which your capital, after the tax on its gains, reaches the requirement. Such a capital pays the
expenses for good and keeps its purchasing power. That is the model behind the sensitivity analysis and the stress test. While you save, the return is taxed when you sell, or every year if you choose the cautious case.
Gains until today aren't taxed in the projection; their tax is shown as deferred tax.

**Range instead of one date.** Prices don't rise evenly, so the Projection page plays through 2,000 futures, each with its own good and bad years
(a Monte Carlo simulation), and shows the first year in which the capital is enough in 25, 50, 70 and 90 % of them.

    growth in a year = (1 + expected return) × e ^ (volatility × random number)

- **Expected return**: what the middle future earns a year over a long time. So the middle is about the year of the model without ups and downs.
- **Volatility** starts with today's mix of assets, loans included: shares and gold 17 % (J.P. Morgan's long-term assumptions for 2026), coins
  55 % (an assumption: Bitcoin varied 3.6 times as much as gold until the end of 2024), things without a market 0 %. Move the slider to change it.
- **Enough** means enough in that year. A future in which the capital was enough once and fell again doesn't count.
- The random numbers are always the same, so the result only changes with your assumptions.
- **Not covered**: a mix that changes with time, and expenses or inflation that vary. A bad start after you stop working isn't part of these years, but
  of *Money lasts to 95* below.

**Scenarios.** The sliders on the Projection page change nothing that is saved. Every figure is shown next to your life as today.

    freedom level = capital after tax ÷ capital requirement (100 % = financially independent)

- **Spend less**: a cut per group (needs, wants, fun). What you no longer spend is invested, unless you switch that off. *Only until I am independent*
  means you live as today afterwards: the cuts add savings, but the capital requirement stays that of today.
- **Markets**: the expected return, 2 points less, 2 points more, or a fall of 30 % right now.
- **Days a year** your capital pays for: freedom level today × 365.
- **Money lasts to 95**: the share of futures in which the capital pays your expenses (less the pension) every year until you are 95, if you stop working in
  the year of your goal. Bad years right after stopping count here.
- **You can stop saving**: the first year from which the capital alone still grows enough to be free in the year of your goal, with the same return every year.
- **Return of each asset**: the base case is the average of all assets by value. For each one, choose what the last 1, 3, 5 or 10 years brought, your own
  number, or the return in your settings. You see the effect at once; **Save** keeps it. A period is saved as such, so the return moves with new prices.

      growth a year (CAGR) = (price today ÷ price then) ^ (1 ÷ years) × (1 + payouts a year) − 1

  Payouts are before tax, each as a share of the price of that day, and averaged over the time you held the asset (at least one year), because the app only knows
  those you received. A period needs a price from its first day or up to 31 days before. An asset shown under another one, such as a Bitcoin ETP under Bitcoin,
  shares its history and choice. The projection counts at least −50 % and at most 100 % a year.
- **What €100 less a month buys** and **what a crash costs**: how much earlier or later you are free, also with the same return every year.

The Google Sheet divided the expenses by the return *before* inflation. That keeps the amount of the capital but not what it buys, so its dates were too
early (it said 2037 where this model says 2041).

*Not tax advice. The E1kv helper sums what your brokers report; check it against their annual tax statements.*
