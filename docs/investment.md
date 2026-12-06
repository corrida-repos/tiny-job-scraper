# Daily Investment Report

The development source lives in `src/pm_scraper/investment`, the static dashboard in
`site/investment`, and the private portfolio schema in `supabase/migrations`.
The daily runner computes the investment section before writing its encrypted
prepared draft. Delivery uses the existing 06:00 Lisbon target, Message-ID and
receipt logic. Investment analysis has a 60-second timeout. Its subprocess
output is captured and stays inside the encrypted draft. Validation never
writes dashboard snapshots. The runner does not use broker credentials or
place orders.

## Deploy the private dashboard

1. Create a Supabase PostgreSQL project. Disable new sign-ups in Authentication.
   Create and confirm the authorised user's account using the Supabase console.
2. Apply the SQL files in `supabase/migrations` in order. In Supabase's SQL
   editor run `insert into investment_private.owners values ('YOUR_AUTH_USER_UUID');`.
   Confirm that the UUID belongs to the intended account.
3. Add repository variables `INVESTMENT_SUPABASE_URL` and
   `INVESTMENT_SUPABASE_PUBLISHABLE_KEY` from the project. The latter must start
   with `sb_publishable_`. Configure the repository's Pages source as GitHub
   Actions. Run **Investment dashboard** to publish. Set
   `INVESTMENT_PAGES_ENABLED=true` to enable deployment on updates to `main`.
4. Create and confirm a separate Supabase Auth user for the daily reporter.
   Register its UUID and the portfolio owner's UUID using
   `insert into investment_private.daily_reporters (id, owner) values ('REPORTER_UUID', 'YOUR_AUTH_USER_UUID');`.
   Add its email and password as repository secrets `INVESTMENT_REPORTER_EMAIL`
   and `INVESTMENT_REPORTER_PASSWORD`. The reporter can read the owner's
   confirmed holdings, archived buy recommendations and reminder setting.
   It can insert a report once per day. Holding confirmations, reversals and
   access to other owners remain restricted.
   Existing installations using the older `INVESTMENT_SUPABASE_SERVICE_KEY`
   and `INVESTMENT_OWNER_ID` can remove both after validating the reporter.
   Recreate the Auth users and reporter mapping when restoring to a new project.
5. For a market feed permitted for this use, set `INVESTMENT_MARKET_DATA_URL` and optionally
   `INVESTMENT_MARKET_DATA_TOKEN` as repository secrets. Until then, the report
   can show confirmed positions and due dates with market prices unavailable.
6. Dispatch the existing daily workflow with `send_email=false` and
   `purge_daily_audit=false`. The run writes its validation draft only inside
   the existing encrypted bundle. Review it before enabling live use.

The daily workflow ensures that Poppler's `pdftotext` is available for XTB
documents. If installation fails, the weather, traffic and jobs report can
continue. The run's **Investment inputs** notices show whether the catalogue
and fee table passed validation, whether the market feed is missing, failed
or empty, and whether a validated strategy is configured. The report includes
a short reason when an XTB document cannot be retrieved or validated.

The GitHub Pages workflow stages the dashboard's fixed static assets and a
generated public project connection in a separate directory. It excludes local
uploads, other data files in the investment directory and local settings.
Read access is enforced by PostgreSQL RLS and changes run through audited
RPCs that check the owner and lock concurrent mutations. Browser tokens are
held in memory and sign-in is required again after a reload. Statement and
screenshot content is processed locally in the browser.

## Upload Corrida’s holdings

All uploads contribute to one Corrida portfolio. **Add holdings** is the
default. Select the holdings date and upload CSV, XLSX or screenshots. Additive
uploads sum quantities by exact XTB symbol, even when the symbol already exists
in Corrida’s portfolio. Files that show the same holdings again should be
submitted as a replacement. A repeat of the exact file bytes is detected before
it can be added twice.

- Choose **Replace an earlier upload** to update or close the holdings from a
  specific added upload. Other uploads keep contributing to the portfolio.
  Use the original holdings date or a later date. Reversing the correction
  restores the previous version.
- Choose **Replace entire portfolio** only when submitting a complete
  update. An explicitly confirmed empty replacement clears the portfolio.
  Earlier files remain in the audit history, and reversing the replacement
  restores the previous holdings.
- Existing uploads recorded under the earlier structure already contribute to
  Corrida. They retain their audit records. Review overlapping statements
  before adding them to the live portfolio.
- Use `symbol,quantity` as the header for a manually prepared file. The
  supported native xStation XLSX layout contains an **Open Positions** or
  **Posições abertas** worksheet with detailed IDs, exact XTB symbols, product
  categories, side and volumes. Review the report date and holdings before
  confirming. [XTB’s guide to exporting reports](https://www.xtb.com/pt/centro-de-ajuda/nossas-plataformas-6/posicoes-abertas-e-ordens-pendentes-resumo-e-geracao-de-relatorio)
- Screenshot OCR runs locally in the browser. Review the suggested quantities
  before confirmation. Plan overview screens with only market values or
  percentages need the details screen or a statement with units. When the
  open-position cards clearly show EUR market value and net profit, OCR can
  suggest those values. Optional CSV fields `market_value_eur` and
  `open_profit_eur` are dated to the upload. Totals require matching holdings
  dates and all relevant amounts.
- Reviewed rows can include `currency`, `exit_on`, `target` and `stop`.
  Corrections to the same upload preserve the current exit plan unless the
  position closes or a field is explicitly revised. The report retains the
  original exit date and shows an explicit reminder when it arrives. Price
  rules require a trading currency and conflicting rules are flagged for review.
- The email and dashboard show sell recommendations and upcoming exits after
  the first confirmed portfolio upload. Only the combined confirmed positions
  can trigger sell reviews. The scoped daily reporter can carry an unresolved
  price alert while the underlying confirmed position remains open.

## Data and validation

The Portugal OMI document index selects the latest effective table. The parser
separates real shares from ETF rows and matches fractional rights by symbol,
ISIN and currency. It quarantines ambiguous entries. The report compares the
two latest effective tables and flags additions, absences and changes. For
confirmed holdings it flags explicit suspensions, close-only status and
changes in ISIN or currency. Absences are shown as missing listings, and only
an explicit broker label is described as removed from trading. The market
feed can report `active`, `close_only`, `suspended` or `delisted` status.
Suspension and removal alerts require a matching identity and a current
broker check. Verified close-only quotes can still inform a held position's
valuation and exit review.
An official catalogue row
alone does not establish a current tradeable quote for an XTB holding. The monitoring feed supplies
its own verified broker status, check time, MIC, provider identifier, ISIN,
currency, execution costs and time-stamped market data. Each run selects the
latest effective Portuguese commission table from XTB's published fees page,
matches its cover date, and cross-checks the threshold, rate, minimum and FX
fee against the public terms. It reads the published example to determine how
XTB charges the order that crosses the monthly threshold. The table effective
20 October 2026 applies the percentage to the part over the limit, subject to
the minimum. If the required terms are missing or inconsistent, buy rankings
and estimated net sell proceeds are suspended. Position monitoring and dated
exit reminders continue. The provider must verify applicable transaction taxes,
exchange charges, spreads and slippage for each trade.
[XTB Portugal fees and dated commission tables](https://www.xtb.com/pt/conta-e-taxas)
Existing ETFs can be monitored using verified quotes matched to the separate
OMI ETF table. The portfolio uses XTB identities. The buy strategy screens fully paid common stocks across markets. Any market value
shown is for confirmed holdings and requires a verified quote for every
confirmed position.

For confirmed EUR holdings on XTB's German market, the daily report can use
[Deutsche Börse's free delayed Xetra feed](https://www.mds.deutsche-boerse.com/mds-en/real-time-data/Delayed-data)
as a reference when a broker-verified quote is missing. This requires no key or
account. It checks the latest completed daily file and matches XTB catalogue
ISINs against EUR Xetra order-book trades. The report and signed-in dashboard label the resulting position value and trade
time as a delayed reference. The feed is scoped to
private, noncommercial reporting under the
[file service terms](https://mfs.deutsche-boerse.com/DETR-posttrade).
The workflow keeps the raw file out of Git, logs, artifacts and Pages.
An exchange trade establishes a reference price. Buy eligibility, sell-price
triggers, executable quotes and historical strategy testing have separate
data requirements. This source currently covers part of the German-market
universe and the exchange retains the files for a short window.

### Historical route to the first broker-independent picks

The report is capped at three fully paid common shares. A historical candidate
needs a frozen strategy, independent review and at least 20 non-overlapping
held-out trades with positive excess returns in EUR after modeled costs.
Production buys remain suspended while the evidence is incomplete.

**Brazil was ruled out for automated retrieval on 3 December 2026.** B3
describes unadjusted history going back to 1986, but the historical quotes
page expressly prohibits automated collection. The general availability of
historical data to distributors does not establish permission to automate
this particular download. [B3 historical quotes and usage notice](https://www.b3.com.br/pt_br/market-data-e-indices/servicos-de-dados/market-data/historico/mercado-a-vista/cotacoes-historicas/)

**Taiwan's public trading pages are unsuitable for unattended collection.**
On the 4 January
2021 source sample, the exchange supplied 1,122 regular-market quotation rows
and 1,106 intraday odd-lot security rows, including 971 with trades. The open-data
catalogue identifies delisting, dividend and total-return datasets covered by
its Open Government Data License. The exchange website's terms require consent
or an approved mechanism for automated downloads. No authorized free intraday
odd-lot archive was verified. The parser supports offline, lawfully obtained
files and is outside the production workflow.
[TWSE website terms](https://www.twse.com.tw/en/terms/use.html)
[TWSE daily quotes](https://www.twse.com.tw/en/trading/historical/mi-index.html)
[TWSE intraday odd lots](https://wwwc.twse.com.tw/en/trading/historical/twtc7u.html)
[Delistings](https://data.gov.tw/en/datasets/11543)
[Dividends](https://data.gov.tw/en/datasets/31612)
[TAIEX total-return index](https://data.gov.tw/en/datasets/11871)

The intraday odd-lot parser reads the first and last **observed** trade prices
in TWD. It rejects a report for the wrong session and preserves rows without
trades. Odd-lot prices and aggregate volume alone cannot establish that an
order would fill. Use published exchange-session times, conservative
participation and a price-limit/no-fill rule. The current €250 modeling budget
requires actual odd-lot evidence for shares whose 1,000-share board lot would
cost more. One broker documents cash accounts and intraday odd lots for
eligible clients, with an 80 TWD per-order minimum commission at the lowest
volume tier as checked on 3 December 2026. Historical executions still need
dated transaction taxes, minimums, FX charges and spreads. At 06:00 Lisbon
the Taipei regular session is already underway or over. Model an entry only
after the report and the time needed to place an order.
[TWSE trading rules](https://www.twse.com.tw/en/products/system/trading.html)
[IBKR venue and eligibility example](https://www.interactivebrokers.com/support/faq/content/taiwan-stock-exchange-twse-equities-1163258335)
[IBKR published commissions](https://www.interactivebrokers.com/en/pricing/commissions-stocks.php)

Before any held-out scoring, verify a dated common-share identity history,
split and dividend terms, terminal proceeds on mergers and delistings, and
the coverage interval of each source. A disappearing quote or a delisting
date leaves a position's final value unresolved. For example, the issuer's
filing for China Life's 2021 delisting records a mix of common shares,
preferred shares and cash. The historical ledger must account for each
component, including amounts paid in lieu of fractional shares. Convert both the
strategy and TAIEX total-return benchmark to EUR with same-window FX. An
end-of-day benchmark requires a matching valuation window. Taiwan's central
bank publishes daily cross-currency inputs going back before the odd-lot
series. The exchange describes intraday odd-lot coverage beginning
26 October 2020. No candidate has been scored on the historical holdout.
[China Life financial statements, note 1](https://www.kgilife.com.tw/en/-/media/files/kgil/about-us/financials/financial-repoerts-en/2023-2q.pdf#page=13)
[TWSE ex-right price archive](https://www.twse.com.tw/en/announcement/ex-right/twt49u.html)
[Central bank daily FX series](https://www.cbc.gov.tw/tw/np-520-1.html)
[TAIEX methodology](https://twse-regulation.twse.com.tw/m/en/LawContent.aspx?FID=FL047579)

Published Taiwan research finds mixed results for simple momentum and
stronger evidence when price trends persist. Treat a long-only persistent
momentum rule as a research candidate. Choose the exact rule, training reuse,
benchmark, holding period and untouched trade dates before running any
evaluation, with a holdout independent of the cited study's sample. The
study's long-short evidence does not establish positive results for Corrida's
cash-only portfolio at this order size. Keep congressional disclosures as an
independently evaluated reference.
[Chen, Hsieh and Lee, 2023](https://doi.org/10.1016/j.pacfin.2023.101943)
[Lin and colleagues, 2016](https://doi.org/10.1016/j.pacfin.2016.03.009)

**Massive Stocks Basic is the leading free API candidate for a US pilot.**
The documented two-year window includes unadjusted daily bars, dated
active/inactive security reference, splits and cash dividends. The free daily
bar data arrives after the US close, before the next Lisbon report. The API
requires an account key. An authenticated GitHub Actions run verified an
unadjusted bar for the 30 November 2026 session. A second run verified an
unadjusted 13 December 2024 market-wide session, one dated common-share
listing before and after delisting, one issuer-reported cash dividend, and
one issuer-reported split. These samples establish API access and schema
compatibility. Completeness across the test dates remains to be verified.
Save the free-plan key as the GitHub Actions secret `MASSIVE_API_KEY` and
run **Massive data check** on `main` with a completed US trading date. The
optional history mode checks the fixed reference samples and logs only status.
The individual's terms permit personal
computational research and restrict distribution. Keep provider inputs and
derived results private to the eligible subscriber. Validate the applicable
subscription terms before giving the dashboard or email wider access.
Check inactive-share history and resolve merger and delisting proceeds against
SEC filings. Verify that turnover, commissions, FX and observed fill timing
are supportable within the two-year window before freezing the holding period
and test dates.
[API pricing](https://massive.com/pricing?product=stocks)
[Security master coverage](https://massive.com/knowledge-base/article/does-massive-have-a-downloadable-security-master)
[Market data terms](https://massive.com/legal/market-data-terms-of-service)
[Authenticated historical checks](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47224953472)
[Discover 8-K](https://www.sec.gov/Archives/edgar/data/1393612/000119312525122107/d928199d8k.htm)
[NYSE Form 25 notice](https://www.sec.gov/Archives/edgar/data/876661/000087666125000350/ruleprovisionnotice.htm)
[Apple dividend history](https://investor.apple.com/dividend-history/default.aspx)
[Netflix split announcement](https://ir.netflix.net/investor-news-and-events/financial-releases/press-release-details/2025/Netflix-Announces-Ten-For-One-Stock-Split/default.aspx)

Run **Massive private research archive** on `main` to capture a batch of up to
50 completed NYSE calendar sessions. The archive stores the original grouped
unadjusted responses, observation times, and a per-session SHA-256 manifest.
It publishes one authenticated encrypted artifact with 30-day retention
and reuses the repository's `STATE_ENCRYPTION_KEY` with a separate encryption
domain. A failed validation prevents publication of a partial batch. These
packets provide the price layer. The weekly test also requires dated security
identities and corporate actions, execution evidence, FX and benchmark inputs.
Enable **listings** on the same workflow to capture up to four dated
snapshots of active US common shares. It follows the provider's listing
cursor until the snapshot is complete and rejects duplicate tickers across
pages. Listing packets use a separate encryption domain. Their classification
is one input to purchase eligibility. Stock suspensions, venue and share
identity still need to be checked as part of the strategy.
Enable **backfill** for a range of up to 381 calendar days. The workflow
seals prices in 25-session packets. With **listings** enabled it captures
the final session of each week in four-snapshot packets. It spaces requests
to stay below the free API rate limit. A failed run can still publish fully
sealed packets so a retry can start after the last completed packet. The
data compiler must check every required session before scoring.
Enable **corporate** to capture the split and cash distribution endpoints
over the requested date range. The packet preserves original ratios, cash
amounts and event dates. A separate review needs to resolve ticker changes,
mergers, delistings and missing settlement terms. Do not apply a cumulative
price-adjustment factor that incorporates later corporate actions.

Run **Massive private research audit** with the price and listing archive
run IDs before using the packets. It downloads ciphertext and checks
the authenticated archive domains, manifest digests, exact price calendar
and complete weekly listing page chains in runner memory. Its output is
a coverage count. It rejects missing and overlapping sessions and does
not calculate returns or write decrypted files.
Enable **normalize** to rehearse building ranking inputs in memory. It
matches USD common shares by their share-class FIGI and excludes
ambiguous or missing identities. Daily turnover is the provider's
unadjusted VWAP times reported volume. This rehearsal checks the data
join without calculating a signal or looking at a strategy outcome.

**J-Quants Free was ruled out as a standalone source.** Its two years of
delayed data include a dated security master. A 12-week delay makes the
free prices stale for daily screening, and cash-dividend history is a
premium feature. [J-Quants data coverage by subscription](https://jpx-jquants.com/en/spec/data-spec)

#### US weekly reversal candidate

The first US candidate is a cash-only adaptation of published weekly
short-term reversal research. The study finds that restricting the universe
to large, liquid US stocks reduces costs in a long-short reversal strategy.
Corrida's single-position long-only implementation will need its own evidence
at the €250 cash budget. The paper's historical performance is insufficient for
promotion. [De Groot, Huij and Zhou, 2012](https://doi.org/10.1016/j.jbankfin.2011.07.015)

The initial test design was recorded on 3 December 2026, before calculating
any candidate rankings, simulated trades or returns. Use January through
October 2025 for data and execution diagnostics. Keep 1 December 2025 through
30 October 2026 reserved as a single held-out period. Data endpoint checks
may establish availability and schema. Freeze the execution cost assumptions,
independent reproduction procedure and complete strategy manifest before
running that period. Keep incomplete November 2025 boundary weeks out.

- Use the point-in-time US exchange-listed USD common-share universe at the
  prior week's close. Match dated codes to share-class identities. Rank
  the 100 highest by median daily USD turnover across the 20 most recent
  completed sessions, with a price and positive volume required on each
  session and the same share-class identity in each dated weekly snapshot.
  The turnover filter is a liquidity proxy for the study's
  large-cap restriction. Resolve ties by share-class identifier.
- Rank that universe by the lowest corporate-action-adjusted return from
  the close one trading week earlier to the prior week's close.
  Select at most one with a negative return, enough cash for one whole
  share at the entry limit after costs, and verified identity and tradability.
  Apply these eligibility checks at the decision cutoff. Keep proceeds and
  residual cash in the portfolio ledger. A failed order leaves cash in place
  for that week.
- Use only information available by the first session's 06:00 Lisbon
  report. Submit the modeled order for the US regular-session open.
  Require the opening minute's high plus modeled spread and slippage to
  fit the prior close plus 1% limit and apply the participation cap to
  observed volume. Otherwise record a non-fill. Use the final regular
  minute's low less sell frictions to model the exit for that US trading
  week, using the published session calendar including shortened weeks.
  Skip single-session weeks. Preserve suspensions and unresolved exits
  in the ledger. Suppress further entries while an exit remains open.
- Compare against SPY with dividends included, converted to EUR using
  the same timestamp-aligned USD/EUR series. Report both the same-entry-to-exit
  comparisons and the continuous benchmark over the holdout including
  weeks when the strategy holds cash. Count only completed non-overlapping
  trades. Record cost and drawdown sensitivity, failed orders and unresolved
  corporate actions. The SPY series is a research benchmark.
- Freeze the dated commission, charge, tax, conversion and slippage model.
  Confirm that the opening and closing trade definitions match the
  simulated venue and order type. Track delisting settlement, including
  share exchange and cash in lieu. An unavailable settlement, trade price
  or cost record requires resolution before the holdout can support promotion.

The SEC lists a zero Section 31 assessment through 3 April 2026 and a
USD 20.60 per million assessment starting 4 April 2026. Its fee advisory
index still listed that as the latest Section 31 advisory on 3 December 2026.
Use assessments on covered sales in the historical model. Separate this
from the broker's customer billing minimums and auction fees. A representative
cash broker's published automatic conversion applies to buys. Model the
cost for converting sale proceeds to EUR separately when the simulation
assumes a EUR cash balance after closing.
[SEC Section 31 advisory](https://www.sec.gov/rules-regulations/fee-rate-advisories/2026-2)
[SEC fee advisory index](https://www.sec.gov/rules-regulations/fee-rate-advisories)
[IBKR cash-account conversion example](https://www.interactivebrokers.com/support/faq/content/autofx-642225504)

The dated research plan uses a €250 cash budget, a fixed per-share stock
commission with a USD 1 minimum, and an explicit spot conversion on each
leg with a USD 2 minimum. It charges modeled odd-lot FX spread plus
dated SEC and FINRA sale fees. The modeled commission does not use a
broker's percentage cap for small orders. This is a conservative
representative scenario based on terms reviewed 3 December 2026.
The historical regulatory changes have separate dates. The plan applies
15 basis points of adverse price friction per leg in the base case and
30 in the stress case, on top of the adverse minute range. These are
model assumptions. Both scenarios cap the order at 0.1% of observed
boundary-minute volume. The dividend scenario uses 30% withholding on
applicable US-source ordinary dividends and reports returns before personal
income tax. Special distributions and different domicile require review.
[Research plan](../config/us-weekly-reversal.json)
[Stock commission example](https://www.interactivebrokers.com/support/faq/content/28238472)
[FX commission example](https://www.interactivebrokers.com/support/faq/content/43893342)
[Odd-lot FX pricing](https://www.interactivebrokers.com/support/faq/content/odd-lot-fx-transactions-1163260635)
[FINRA phased fee table](https://www.finra.org/sites/default/files/2024-11/NOF-IMM-EFF-FINRA-2024-019.pdf)
[IRS dividend withholding](https://www.irs.gov/publications/p515)

The registration run recorded the strategy plan digest before any
historical outcome was calculated. The data lock binds the eventual
scoring commit and the encrypted price, listing, action, execution,
settlement, eligibility and FX packets. The plan registration covers
the predeclared method. Independent review and the encrypted evaluation
must still verify the actual input fingerprints.
[US research plan registration](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47229905487)

The full price and listing audit verified all 255 US sessions and 53
weekly snapshots from 27 October 2025 through 30 October 2026.
[Historical coverage audit](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47326676705)

The exchange halt history pages advertise a rolling year of coverage for
the relevant records. On 4 December 2026 that does not cover the first
holdout decision on 1 December 2025. Verify the opening cohort using
dated archival notices or another authorized source. Missing halt history
must remain an evidence gap. Keep the registered holdout dates in place.
[NYSE historical halts](https://www.nyse.com/trade/trading-halts)
[Nasdaq Trader halt history](https://nasdaqtrader.com/Trader.aspx?id=TradingHaltSearch)

The SEC suspension archive has dated orders that cross the first holdout
decision. It covers Commission suspensions. A separate public repository
offers historical exchange-halt CSVs, but publishes no recognized license
and cautions that some symbols reflect later renames. The holdout does not
use those CSVs as historical eligibility evidence.
[SEC suspension covering 1 December 2025](https://www.sec.gov/files/litigation/suspensions/2025/34-104180.pdf)
[Public halt archive documentation](https://github.com/Quant-Lodge/ticker-reference-data/blob/main/README.md)

The Cboe annual 2025 CSV was available directly, but its market scope is
Cboe listed issues. It cannot certify the Nasdaq or NYSE opening cohort.
[Cboe historical downloads](https://www.cboe.com/us/equities/notices/halts/)

**Decision on 4 December 2026: no-go for production promotion.** The
encrypted price, listing, currency and action inputs are available and the
issuer review leads have been collected. Point-in-time trading eligibility
still lacks a verified source for the opening cohort. FINRA's public historic
halt listing is an OTC dataset, outside this exchange-listed universe. The
holdout outcome has not been measured. Keep the candidate out of the report
while pursuing a complete authorized halt source.
[FINRA OTC halt history](https://otce.finra.org/otce/tradingHalts)
[Encrypted SEC filing leads run](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47327651706)

A separate study could use 5 January through 30 October 2026. This interval
has 43 complete trading weeks in the NYSE calendar and falls within the
exchanges' advertised rolling halt history as of 4 December 2026. This is
a feasibility check only. Verify an authorized dated export and confirm
that it covers halts already open at the first cutoff before registering
a replacement plan. The original holdout remains unscored.
[Nasdaq dated halt search](https://classic.nasdaqtrader.com/Trader.aspx?id=TradingHaltSearch)
[NYSE halt history](https://www.nyse.com/trade/trading-halts)

The **US stock research holdout** workflow uses a successful plan
registration run and a JSON object of archive run IDs. Run **inventory**
with `prices`, `listings`, `corporate` and `fx` to prepare an encrypted
list of affordable candidates for issuer and venue review. Add the
`eligibility` archive for **prepare**. **Collect** reads the resulting
`orders` archive and seals execution minutes. **Freeze** takes the four
market archives plus `eligibility`, `settlements` and `execution` and
prints the lock digest. **Evaluate** uses those same archived files, the
same commit, and the returned lock digest. It saves results encrypted and
leaves promotion and the production report subject to independent review.

The ECB reference adapter verified 264 dated USD-per-EUR observations from
20 October 2025 through 30 October 2026. A dated rate becomes eligible
from 17:00 Frankfurt time under the model, with the previous published
observation used before that cutoff. This avoids applying the day's
reference rate at the US open. Apply the same rule to the strategy and
benchmark. The ECB's rates are reference values, so the simulated conversion
still requires a separate broker cost and sensitivity assumption.
[ECB daily USD/EUR series](https://data.ecb.europa.eu/data/datasets/EXR/EXR.D.USD.EUR.SP00.A)
[ECB publication timing](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html)

The free Massive feed documents unadjusted one-minute aggregates and
excludes historical tick trades and quotes. Minute volume is a proxy for
the opportunity to trade. Apply a small participation cap and adverse
minute prices, and account for spreads and slippage separately. These
inputs cannot identify bid-ask depth, auction priority or an actual fill.
[Minute aggregate coverage](https://massive.com/docs/rest/stocks/aggregates/custom-bars)
[Historical quote availability](https://massive.com/docs/rest/stocks/trades-quotes/quotes)

#### Free-data opening-minute variant

Databento and paid exchange archives are outside the approved data budget.
The original weekly reversal plan retains its documented no-go and remains
unscored. This variant is a separate research protocol, recorded before any
trade outcomes were calculated. Use the same 1 December 2025 through
30 October 2026 dates, archived inputs, ranking, EUR costs and benchmark.
Keeping the dates fixed avoids choosing a period based on outcomes.

- Freeze one hypothetical limit order per week at the 06:00 Lisbon cutoff
  using only dated listing identity, paid common-share evidence, prior prices,
  available FX and the cash budget. Apply any documented restriction already
  known at that cutoff. Missing share-class evidence blocks the decision.
- Determine execution separately using the observed first regular-session
  minute. Require the adverse price plus modeled costs to fit the limit and
  retain the volume participation cap. An authenticated response confirming
  no qualifying trade or inadequate volume produces a no-fill. A failed
  request, invalid payload or unavailable date remains an evidence gap.
  No later retry window or replacement candidate is allowed.
- Use the existing close, corporate action and delisting rules, with
  unresolved exits kept unresolved. Do not assign zero proceeds to a missing
  quote. Report every week, including cash weeks, against the continuous and
  matched-window EUR benchmark.
- Opening-minute trades support a modeled historical fill. They do not
  establish that a share was unrestricted at 06:00 Lisbon or that a real
  order would have executed. Live picks require their own current trading
  status verification. Require the unchanged numeric and independent review
  gates before any promotion.

The [opening-minute registration](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47544888037)
binds this distinct policy. Bind its own evidence packets before evaluating
it. The current report remains in research mode.

On 5 December 2026 the public SEC index returned 12 orders for 2025 and
four for 2026. All 16 linked PDFs yielded an explicit symbol and Eastern
Time suspension interval. Six intervals overlapped the frozen window,
including MAMK through 1 December 2025 at 23:59 Eastern. For each candidate
match, verify the issuer identity and whether the order was available at
the decision cutoff before marking a restriction as known. When the SEC
index timestamp is after the cutoff, retain the order for execution review.
Exchange-level halt coverage remains incomplete.
[SEC trading suspensions](https://www.sec.gov/enforcement-litigation/trading-suspensions)

On 6 December 2026 the separate Nasdaq Trader dated RSS feed returned
date-matched halt records for 14 and 28 November 2025, 1 December 2025,
and 15 and 30 October 2026. A Sunday control returned zero items. The
1 December feed returned 60 records and its declared count agreed.
The history form's one-year search window does not describe this
endpoint's observed retention. The RSS check establishes retrieval
for those sample dates. Point-in-time availability, carried-over halts,
listing identity, and full-period coverage still need verification.
[Nasdaq Trader halt feed](https://beta.nasdaqtrader.com/Trader.aspx?id=TradeHaltRSS)
[Dated 1 December 2025 XML](https://www.nasdaqtrader.com/rss.aspx?feed=tradehalts&haltdate=12012025)

The private historical archive was subsequently restored and validated
for all 255 requested sessions from 27 October 2025 through 30 October
2026. It contains 14,016 notices, four without a trade-resumption time.
The initial screening of 266 possible entry and exit minutes for the
reviewed share classes found no overlapping notices by symbol and primary
venue. This supports an execution-evidence cross-check. The archive begins
before the holdout but does not establish the absence of earlier
carryovers or the publication time of each historical notice.

For private issuer review, download the encrypted `issuer-leads` artifact
into an `issuer-leads` subdirectory of a protected directory outside the
checkout. With the existing encryption key loaded privately, use
`python -m pm_scraper.investment.us_holdout_runner open-issuer-leads`
with `--plan`, `--registered-plan` (the registered SHA-256), `--inputs`
(the protected directory), and `--output` (a new private file). This is
a local review command. It writes the file with owner-only permissions.
Add `--check-sec-suspensions` with Poppler's `pdftotext` installed to
annotate the file with orders covering the simulated opening. The review
records whether each match was public at the cutoff. An empty match list
covers SEC orders only and leaves other exchange restrictions unknown.
Add `--check-sec-covers` to match single common-share listings and verify
that any class named on the cover also appears in the paid-share clause.
Ambiguous share classes still need manual review.
Verify the filing, exact listed share class, and decision cutoff before
sealing eligibility records. The leads alone do not establish eligibility.

GitHub-hosted runners received HTTP 403 from EDGAR submissions, index,
and exhibit endpoints. To collect filings from an environment where the
SEC permits access, run the US holdout workflow's `export-inventory`
stage with the registered plan, the matching inventory run, and a public
age recipient. Keep the corresponding identity outside the checkout.
Decrypt the one-day artifact in that private environment, verify its
registered plan digest, and collect the dated filings there. Actions
never exports the runtime encryption key.
[EDGAR access check](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47545952547)

With age installed, `scan-exported-issuers` performs this local collection
directly from the downloaded encrypted packet. Pass the frozen
`--plan` and `--registered-plan`, the artifact directory as `--inputs`,
the private identity path as `--age-identity`, and an unused path outside
the checkout as `--output`. Use `--top-candidate-only` for a coverage
check of the first affordable candidate per week. `--check-registrations`
includes dated registration documents and `--check-sec-covers` adds
the tagged cover match. The command logs aggregate counts.
For long local scans, add `--issuer-checkpoints` with an owner-only
directory outside the checkout. The command records completed issuer
groups and resumes only when the dated inputs and scan options match.
Use `--prior-issuer-leads` with a completed private scan to reuse the
filing references against a refreshed inventory. Reuse requires the
same plan, scope, decision dates, and security identities. Cover
decisions are recalculated against the refreshed exchange data.

The `liquidity-audit` workflow measures weeks with affordable whole shares
after dated EUR FX and entry costs. Use `--check-sec-covers` and
`--check-sec-suspensions` on the refreshed inventory, then compile it with
`provisional_liquidity_review` and seal it to the Actions public recipient.
Import it with `import-liquidity-coverage` and pass that run under the
`liquidity-coverage` archive role alongside `prices`, `listings` and
`fx`. The audit accepts this provisional evidence and logs aggregate counts.
The evaluation stages require independently reviewed eligibility packets.
The one-share smoke test found one affordable week across all 48 archived
decision weeks. That run only verifies the import and affordability
calculation. It contains no strategy scores or fill assumptions.
[Affordability smoke test](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47548963052)

The first local pass produced 49 exhibit leads across 37 of the 48
candidate weeks. The top-ranked affordable stock had an exhibit lead
in one week. The same-filing cover check matched 21 candidate rows
across 16 weeks. These are source-coverage counts. No hypothetical
orders were selected or scored from this pass.

The free Massive access check returned an AAPL regular-session opening
minute at both holdout boundaries. This verifies endpoint access on
those dates. Coverage and pricing for the frozen orders still require
their own evidence.
[1 December 2025 access check](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47547237144)
[30 October 2026 access check](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47547250626)

**5 December 2026 decision. No-go on current evidence.** The top-ranked
affordable candidate had a filing lead in five of 48 decision weeks
after adding dated registration documents. Three of the five passed
the exact cover and paid-share clause check. Three lookups were
unavailable, and 40 yielded no qualifying lead. The frozen protocol
blocks a decision when the required share evidence is missing. No
execution data for those orders or strategy returns were examined.

The next free-data route is to test whether a historically dated,
verified common-share universe has enough liquid members for a separate
strategy registration. Define eligibility before ranking and before
observing the held-out fills. Preserve venue and issuer identity,
delistings, and the decision cutoff for each member. Measure coverage
first and register a distinct plan only if it can plausibly supply at
least 20 non-overlapping trades. The opening-minute variant above
stays frozen and unscored.

The [verified-universe draft](../config/us-weekly-reversal-verified-universe.json)
keeps the original calendar, costs, and return rule. It changes the order
of operations by applying dated share eligibility to the liquid universe
before ranking. A partial affordability audit found at least one
provisionally evidenced, affordable whole share in 37 of the 48 weeks.
That is enough to register a separate plan for evaluation. The full
universe review must finish before selecting any orders. There are no
return results yet. Select `verified_universe` in the registration,
FX archive, and holdout workflows.
[Partial affordability audit](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47636639896)
[Verified-universe registration](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47636745081)

The completed private filing review examined all 4,800 dated records.
It approved 133 observations across three distinct share classes and
excluded 4,265 with insufficient qualifying evidence and 402 with
unavailable source details. These counts describe the provider and
filing evidence. The strategy separately checks the signal and
affordability before it selects any modeled orders.
[Final eligibility import](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47638397760)

The registered plan prepared 29 hypothetical entry windows out of the
48 decision weeks. That count is the upper bound on completed trades.
Minute evidence is collected only for those frozen windows. These
results provide no fill, return, or promotion determination yet.
[Order preparation](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47638448009)
[Execution evidence collection](https://github.com/corrida-repos/tiny-job-scraper/actions/runs/47638581595)

The encrypted results include trade concentration and an exploratory
interval for mean weekly EUR excess versus matched SPY exposure. The
interval uses fixed four-week blocks across the full decision calendar,
with zero matched exposure in cash weeks. It describes sample uncertainty
and does not change the registered numeric gates.

For a cost check independent of holdout prices, the frozen €250 model
was run with synthetic entries of four shares at $60, two at $130,
and one at $230, constant EUR/USD of 1.10, and ample trading volume.
Break-even required a gross stock-price gain of 2.65% to 2.95% under
base costs and 2.96% to 3.26% under stress costs. This excludes dividends
and personal taxes and precedes comparison with SPY in EUR. The fixed
charges leave a high hurdle for a weekly signal at this trade size.

IBKR's public AutoFX guidance describes a typical 0.03% adjustment for
covered conversions and says that sales proceeds are not automatically
converted back into the base currency. A future plan may evaluate an
account configuration with a documented lower-cost buy conversion,
keeping the cost of selling or holding USD visible. Verify the fee
schedule and effective period before modeling that route.
[IBKR AutoFX pricing and conversion scope](https://www.interactivebrokers.com/support/faq/articles/642225467)

For a separate present-day cost sensitivity, the Trading 212 Invest
terms for Portugal list no trading commission and a 0.15% currency
conversion fee. The provider currently lists Portuguese residents under
Trading 212 EU GmbH. Repricing the same synthetic trades at 0.15% FX
per leg with no brokerage minimum, and retaining the frozen spread,
slippage and regulatory charges, gives approximately 0.60% base and
0.90% stress break-even gains. The 2021 provider announcement establishes
the fee's introduction for Invest generally. It does not by itself
establish which legal entity and all costs applied to Portugal throughout
the historical holdout. This sensitivity leaves the frozen fees intact.
[Portuguese Invest pricing](https://www.trading212.com/PT/terms/invest)
[Supported countries and entities](https://helpcentre.trading212.com/hc/en-us/articles/12933782261917-What-are-the-supported-countries)
[Original pricing announcement](https://community.trading212.com/t/introduction-of-fx-conversion-fee/46787)

### Prospective exchange research

The daily workflow also joins
[Xetra's dated instrument reference](https://www.cashmarket.deutsche-boerse.com/cash-en/trading/Tradable-Instruments-Xetra/)
to the exchange's completed delayed trade file by ISIN. It captures the EUR
share listings and their statuses, first and last eligible trades and volume.
New research bars match both the ISIN and the exact Xetra on-book segment.
Cancellations apply only within the trade's segment. Conflicting records
for one trade ID and conflicting prices at an opening or closing timestamp
are excluded from the relevant observation. The opening volume records the
size printed at that opening timestamp. Listings with missing prices remain
in the snapshot. The workflow retains
source links, content digests, the quote cutoff and the actual listing
observation time. Today's reference file cannot establish past listing
membership. The first snapshot of each session is immutable.

Each new session can also retain three timestamped research inputs:

- Top bid, ask and displayed sizes from a bounded sample of
  [Xetra's delayed pre-trade file](https://mfs.deutsche-boerse.com/DETR-pretrade)
  in the first five regular-session minutes and near the close. The file
  segment must match the listing reference. Each sample records its digest
  and byte count. The opening reader downloads up to 96 MB and decompresses in chunks,
  with caps on expansion and processing time. The closing sample remains
  capped at 2 MB. Expect roughly 2 GB of opening-book downloads per month at
  the observed file size and 22 sessions. Weekends and retries reuse existing
  snapshots. Even a complete file can lack usable quotes for some listings.
  An opening sample supports cost and liquidity checks for that historical outcome,
  without establishing an actual fill or an executable auction quote.
- The observed
  [IBKR Ireland fixed direct-routing stock commission for Germany](https://www.interactivebrokers.ie/en/pricing/commissions-stocks.php),
  with its page digest. It is a cost scenario for a whole-share EUR order.
  Its observation date establishes when it was seen. It provides no evidence
  about earlier fees.
- The latest available
  [Xetra newsboard notices](https://www.cashmarket.deutsche-boerse.com/cash-en/Stay-Informed/newsroom/Xetra-Frankfurt-Newsboard),
  with official publication times and links. These can identify events for
  reconciliation. Complete dividend cash flows and terminal settlements
  still require separate evidence.

Inputs can be missing independently. The report flags gaps, and these
observations never turn an incomplete test into validation.

The normal encrypted runtime checkpoint retains these observations in SQLite.
A manual validation archives them only in its encrypted test artifact. To export
an already decrypted database into a private work directory, run:

```sh
PYTHONPATH=src python -m pm_scraper.investment.observations /private/state.sqlite3 --output /private/xetra.jsonl
```

These observations build an auditable dataset for research. Before using them
for an independent test, supply corporate actions, delisting outcomes,
verified common-stock classification, comparable factors, a EUR total-return
benchmark and dated execution costs. Record the approved research and holdout
windows before evaluating the holdout. The
[deprecated Xetra Public Dataset](https://registry.opendata.aws/deutsche-boerse-pds/)
did not provide an accessible supported history for this setup. The public
HistoricalIndexPrices and sp500-data repositories supplied no repository license
or verified redistribution rights for their aggregated vendor datasets. They
were excluded from automatic ingestion.

### Xetra momentum pilot

New snapshots store the regular-session prices and a separate price
observation for the accumulating iShares Core DAX UCITS ETF
(`DE0005933931`). The ETF is a large-cap proxy for the German-market pilot.
Archive observations are raw prices. Verify any splits or other events
before using the series as a EUR total-return benchmark. Older snapshots stay readable. Bars without a verified segment do
not count toward Xetra momentum warm-up or frozen execution evidence. The daily
buy section shows progress toward 127 consecutive sessions, the endpoints
needed for a 126-session return.

The signal builder consumes the private Xetra JSONL export and a reviewed
JSON file keyed by ISIN and ISO session date:

```sh
PYTHONPATH=src python -m pm_scraper.investment.momentum_inputs /private/xetra.jsonl \
  --reviews /private/returns.json --output /private/signals.json
```

Every reviewed daily row contains `source` (HTTPS), `available_at` (UTC or offset
timestamp), `close_eur` and `total_return_level`. The current row also carries
`common_stock`, `issuer_country` (DE for this pilot), `fully_paid_cash_equity`,
`additional_liability`, `issuer_lei`, `sector` and `minimum_notional_eur`. Build the return
levels from verified splits and distributions. The builder requires every
session in the window, matches each close against the archive and uses only
evidence available by the recorded signal cutoff. Its output supplies
`signals` and `universe: "market"` for the existing backtest. The test dataset
also needs independently reconciled execution bars, costs, settlements and a
total-return benchmark. The signal export itself is research input.

The workflow captures the [ESMA FIRDS equity release](https://www.esma.europa.eu/document/firds-instructions-access-and-download-full-and-delta-reference-data-files)
and retains the Xetra on-book segment classifications, source digests and
observation time inside the encrypted archive. It reuses a complete release
within its seven-day validity window. ESMA's [register terms](https://registers.esma.europa.eu/publication/legalNoticePage)
govern use of the reference data. Instrument rows also have to match the
daily Xetra listing by ISIN and segment. The ISO 10962 CFI must identify an
unrestricted, fully paid common share, the issuer LEI must match the review,
and reported admission and termination timestamps must support the signal.
Partly paid or conflicting records fail the check. Weekly classifications
provide dated reference evidence. The daily Xetra listing and issuer review
still cover more recent changes. [ISO classification examples](https://committee.iso.org/sites/tc68/home/news/content-left-area/news-and-updates/add-a-post-5.html)


### Build adjusted returns from reviewed corporate actions

The return compiler can replace manually supplied daily total-return levels.
Each symbol has `start`, `through`, a dated and sourced `classification`
with the same issuer, security and sector fields used by the signal builder,
and a `coverage` list of nonoverlapping review intervals. A coverage interval
has `start`, `through`, HTTPS `source`, and `available_at` at or after the
session close. Record the evidence that supports coverage on dates without
an action.

For an effective session with a verified distribution or split, use
`actions[YYYY-MM-DD]` with `share_multiplier`, `cash_eur_per_prior_share`,
`available_at`, and HTTPS `source`. Use documented EUR cash per share held
before the event. When several events share a date, provide reviewed
combined terms in those same units. The compiler links each prior level by
`(share_multiplier × close + cash) / previous_close`. It keeps the actual
availability times of the price, evidence and previous adjustments.

Resolve each exchange lead in the covering interval's `resolved_leads` by
ID, with an HTTPS `source`, `available_at`, and `outcome` of
`no_position_effect` or `reflected_in_execution`. The latter requires
documented action terms. Use the existing settlement process for delistings.
Supply any dated `order_terms` by session. Missing archive sessions or
unresolved actions stop the build.

```sh
PYTHONPATH=src python -m pm_scraper.investment.adjusted_returns /private/xetra.jsonl \
  --series /private/reviewed-actions.json --output /private/returns.json
```

For the encrypted Actions build, pass `--return-series /private/reviewed-actions.json`
to `research_build pack` in place of `--reviews`. The workflow then calculates
the levels from its encrypted checkpoint. Corporate-action source coverage
and the actual payouts still require verified inputs.

### Compile reviewed execution evidence

To freeze a test for the existing evaluator, compile the same observations and
reviewed returns with a separate, private execution-evidence file:

```sh
PYTHONPATH=src python -m pm_scraper.investment.pilot_dataset /private/xetra.jsonl \
  --reviews /private/returns.json --execution-evidence /private/executions.json \
  --output /private/pilot.json
```

The execution file declares `coverage_start`, `coverage_end` and
`research_through`. Start coverage before the evaluation and include
every regular Xetra session in the evidence window. Supply:

- A `decision_days` object keyed by Xetra session date. Each row has the
  point-in-time screening `cutoff` with a time zone, an HTTPS `source` for the
  coverage review and the complete reviewed list of `eligible_isins` before
  scoring. Use an empty list only when the screen completed and found no
  eligible securities. The cutoff must be on the report date and at or before
  06:00 Lisbon. A nonempty review must match the generated ISIN list and its
  recorded cutoff exactly. A missing or mismatched screen stops evaluation
  when that session could have been used to enter a qualifying trade.
- A `benchmark` object keyed by date. Each row has `isin`, `raw_open_eur`,
  `total_return_level_eur` and an HTTPS `source`.
- An `executions` object keyed by ISIN and session date. An opening row has
  `isin`, `source`, `open_eur`, boolean `liquidity_ok`, `fee_schedule`,
  `prior_monthly_turnover_eur` and the four `costs` fields documented below.
  The opening price must match the archived print within five minutes of
  regular opening. Require an opening-order-book sample on the same segment.
  The modeled half-spread must cover the sampled half-spread, and slippage
  must cover the absolute move from the print to the sampled midpoint as a
  fraction of the print. An entry larger than the sampled ask size is
  treated as unfilled. Insufficient displayed size at exit leaves the
  trade unresolved and stops the evaluation. The book is outcome evidence
  for the backtest, separate from the cost estimates available at decision
  time. A documented terminal event uses `delisting_settlement`,
  `settlement_documented`, `settled_at` and `net_settlement_eur_per_share`
  in place of the opening data. Use a zero settlement only when supported
  by the source.
- For both execution row types, `share_factor` is the cumulative number of
  shares per original reference share after splits. `cumulative_net_cash_eur`
  is the cumulative distribution per original reference share. The evaluator
  sizes at the raw entry price, then adjusts the number of shares at exit.
  Fractional proceeds that cannot be reconciled prevent validation.
- Each execution row also needs a `corporate_action_review` with `start`,
  `through` and an HTTPS `source` covering the interval from the preceding
  reviewed execution date plus one day (or `coverage_start`) through this
  row's date. Review unscoped market notices using the exchange and issuer
  documents and record the coverage source here. Use `outcome_source` to cite
  the documented cash, share ratio or terminal proceeds whenever the
  cumulative numbers change or the row records a settlement.
- The private compiled file lists `corporate_action_leads` by stable ID. A first
  compile can identify leads before the execution review is complete. For
  each lead scoped to the ISIN within the interval, list its ID in the
  same row's `corporate_action_review.resolved_leads` with an HTTPS `source`
  and an `outcome` of `no_position_effect` or `reflected_in_execution`.
  Include the relevant evidence even when the outcome is zero.
- A `fees` object keyed by schedule identifier. Each schedule includes the
  existing commission fields, the HTTPS source, `effective` and
  `verified_through`. Include the predeclared `walk_forward` or
  `holdout_plan` object when preparing the corresponding evaluation.

The compiler records dated gaps. The Xetra evaluator uses the exact first and
last regular opening sessions inside the declared window for full-window
benchmark excess return. A missing boundary makes excess return unavailable.

A signal is eligible for the holdout only if its scheduled exit falls inside
the declared window. The evaluator makes that decision before inspecting
future executions or settlements. When an eligible order lacks entry or exit
evidence, the result records the gap and stops scoring subsequent cohorts
whose eligibility depends on the cash released by that trade. Evaluation
version 12 is required for promotion. Promotion still requires independent
review. For a frozen forecast, the evaluator fixes the order's whole-share
quantity using the decision-time fee estimates. It checks the opening print
plus modeled spread and slippage against the recommended entry range.
When the price is outside the range, displayed ask size is too small, or the
fixed order would exceed the available cash, it records no fill. It never uses
future costs to resize the planned order to a smaller holding.

The public newsboard is a rolling capture and may omit earlier notices. Its
headlines and observed listing changes identify events to investigate. The
official instrument reference also supplies a dated cum/ex indicator. A
cum flag points to the next Xetra session and an ex flag points to the
effective session. These signals establish that an adjustment requires
review without assigning cash or share terms. A missing
listing may reflect a halt or reference change. A deletion notice cannot establish
terminal value. Review independent exchange, issuer or authoritative settlement
documents before recording holdings adjustments, distributions or proceeds.
The file contains private research evidence and belongs with the encrypted
dataset and review material.

The same daily workflow runs an archive-only stage at 00:47 UTC Tuesday
through Saturday for the previous Xetra session. It skips triggers delayed
past 03:00 UTC, leaving the morning report free to capture the session.
The archive stage uses the existing concurrency guard. No email or Gmail
credentials are involved. A stale source file is reported as a gap when the
latest expected session is missing. Exchange holidays reuse the existing
snapshot for the latest regular session.

Use the daily workflow's **capture_market_only** manual input to recover a
recent session or seed the production archive. It writes the encrypted
checkpoint through the existing concurrency guard. Email and saved delivery
metadata are untouched. Leave the input false for an ordinary dry run.

The buy section reports consecutive verified benchmark opens and names the
missing sources for the latest expected Xetra session. The capture-only
summary records the same public-data coverage, without securities or
portfolio details. Reviewers can inspect dates and gaps in a private local
copy of the archive:

```sh
PYTHONPATH=src python -m pm_scraper.investment.observations /private/state.sqlite3 \
  --coverage-as-of YYYY-MM-DD --output /private/xetra-coverage.json
```

Archive coverage describes observed inputs. Benchmark adjustment, complete
costs, corporate-action treatment and holdout performance still require
validation.

### Register the frozen Xetra plan before the holdout

Once the training analysis is finished, save the exact prospective
`holdout_plan` object as private JSON, including the frozen forecast. Use
the current evaluator version to compute its digest:

```sh
PYTHONPATH=src python -m pm_scraper.investment.holdout_registration /private/plan.json
gh workflow run investment-backtest.yml --ref main -f plan_sha256=PLAN_SHA256
```

Record the successful registration run ID in
`INVESTMENT_HOLDOUT_REGISTRATION_RUN_ID`. GitHub receives only the plan digest
in this dispatch. The evaluator checks the Actions run and registration job
on `main`, uses GitHub's creation timestamp, and matches the digest against
the plan in the encrypted dataset. The creation timestamp must fall after
the recorded research window and before the first holdout date at Lisbon
midnight. A late or unmatched registration cannot support promotion.
Independent review still checks that selection was frozen and that earlier
registrations or test results did not influence the chosen plan.

### Build from the encrypted checkpoint in GitHub Actions

The manually dispatched investment evaluation workflow can compile a dataset
directly from the current encrypted checkpoint on `runtime-state`. Package
the same reviewed returns and executions used by the local compiler:

```sh
PYTHONPATH=src python -m pm_scraper.investment.research_build pack \
  --reviews /private/returns.json --execution-evidence /private/executions.json \
  --output /private/research-input.enc
```

Add `--benchmark-workbook /private/dax.xls` if privately using the issuer
workbook. The operator and Actions use
`INVESTMENT_HOLDOUT_ENCRYPTION_KEY` for the packet and final dataset.
Upload only the encrypted packet to private HTTPS and set Actions secret
`INVESTMENT_RESEARCH_INPUT_URL`, with optional
`INVESTMENT_RESEARCH_INPUT_TOKEN` for bearer authentication. Then dispatch
on `main` using the encrypted packet's digest printed by the pack command:

```sh
gh workflow run investment-backtest.yml --ref main \
  -f research_input_sha256=ENCRYPTED_PACKET_SHA256
```

This dispatch uses read-only GitHub permissions, reads the encrypted state
with the existing key, and uploads only `holdout.enc`. The output contains
the checkpoint commit, compiler commit and packet digest. The SHA-256 printed
by the build is the plaintext dataset digest used to pin evaluation. Review
the encrypted output for evidence gaps before evaluating it. The build does
not mutate production state, send mail or promote a strategy.

### Import a benchmark workbook for private research

The German iShares fund page for ISIN `DE0005933931` offers a spreadsheet
under **Herunterladen**. Save the original SpreadsheetML export in the
private research directory and pass `--benchmark-workbook /private/dax.xls`
to the compiler. This option replaces the manual `benchmark` rows for the
entire dataset. Carry the original file with the private research evidence
so a reviewer can check the SHA-256 recorded in the compiled dataset.

The compiler verifies that the fund is EUR-denominated and accumulating.
For each Xetra session, it multiplies the observed regular-session opening
print by the same-date issuer **fund** total-return level divided by fund NAV.
The result is an adjusted opening benchmark proxy. The index column, closing
NAV alone and later opening prints are excluded. This adjustment uses data
published after the open and is confined to outcome measurement. Review
comparability around fund splits and changes in the issuer's calculation
before freezing a strategy.

An issuer publication lag or any missing input leaves a dated evidence gap.
The workbook tested on December 2, 2026 contained 6,556 dates with both
inputs, ending November 26. The issuer download is for private research and
the workflow does not download or redistribute the workbook. Keep it out of
commits, Pages and Actions artifacts.

- [Issuer fund page](https://www.ishares.com/de/privatanleger/de/produkte/251464/ishares-dax-ucits-etf-de-fund)
- [Issuer website terms](https://www.ishares.com/de/privatanleger/de/nutzungsbedingungen)

### Use a reviewed screen in the daily report

After independent promotion, the Xetra buy path uses the encrypted runtime
checkpoint for screening inputs. The optional market feed still supplies
portfolio marks and inputs for other strategy scopes. A missing, late, or
inconsistent Xetra screen produces a no-pick explanation in the email.

A private daily review contains `decision` (the day's `decision_days` row
described above), `returns` (reviewed observations keyed by ISIN and session),
and `fees` (the dated schedules used by `order_terms`). Each order-terms row
also cites an HTTPS `source` for the spread, slippage and costs. The signal
builder uses the five regular Xetra sessions preceding the decision date as
a conservative cost check. It raises each leg's modeled spread and slippage
to at least the maximum observed half-spread and absolute opening-to-midpoint
move across those sessions. It retains higher reviewed figures and leaves
the reviewed commission schedule, exchange fees and taxes in place.

Only samples already archived at the decision cutoff are eligible. The
private output keeps the five dates and source URLs. Missing observations
leave the candidate in the ranked universe without usable execution terms.
The live screen withholds picks when a reviewed candidate lacks those terms.
This scenario estimates prospective costs and is distinct from the opening
evidence used to score actual holdout outcomes.

Once the operator has the independently reviewed file and the existing state
key in their private environment, package it for Actions:

```sh
PYTHONPATH=src python -m pm_scraper.investment.review_transport /private/review.json \
  --output /private/review.enc
```

Upload only `review.enc` to an approved private HTTPS location. Set Actions
secret `INVESTMENT_XETRA_REVIEW_URL` to that location and, if its read access
uses a bearer token, store the token as `INVESTMENT_XETRA_REVIEW_TOKEN`. Run the
existing daily workflow in review intake mode with the encrypted file digest
printed by the packaging command:

```sh
gh workflow run daily-jobs.yml --ref main -f xetra_review_sha256=ENCRYPTED_FILE_SHA256
```

Intake authenticates the envelope using a separate key derived from the existing
state key. The digest pins the approved encrypted file. The job checks the
decision date, prior 127 Xetra sessions, reconstructed ISIN set and dated
execution costs before updating the state. It uses the report concurrency
guard and sends no email. A repeated import of the same review is idempotent.
A conflicting review for the date is refused. The summary contains only the
mode, delivery status and whether the checkpoint changed.

The report requires receipt and all signal observations by the report cutoff.
Only the operator and the workflow need access to the state key. The optional
private local import remains available for preparing research copies:

```sh
PYTHONPATH=src python -m pm_scraper.investment.xetra_live /private/state.sqlite3 \
  --review /private/review.json
```

Generating a complete daily review automatically is still pending until the
underlying evidence is available. The intake mode does not promote a strategy
or change the normal delivery schedule.

### Verify the populated email

A regular manual workflow run with `send_email=false` prepares the consolidated
email and seals it in `validation.enc`. In its private `email.json`, the
`investment_buy_preview` result records whether a populated buy section passed
verification, the number of cards, and the buy section digest. The public
summary carries no pick details.

Scheduled preparation runs the same check before saving the immutable
prepared draft and calling Gmail. It checks each buy card and the entry range,
net upside, planned exit and main risk in both plain text and the production
HTML. If verification fails, the email explains why buys were withheld and
keeps the rest of the report. An encrypted preview with test data verifies
rendering only. Production promotion still requires independent results.

### Fit and freeze a momentum price forecast

After walk-forward research selects an eligible horizon and threshold, fit
the median gross price return on the pinned research dataset. Use the same
horizon, score threshold and budget in the holdout. The research window
must end before the holdout starts and contain at least 20 clean cohorts
and positive benchmark excess after costs.

```sh
PYTHONPATH=src python -m pm_scraper.investment.backtest /private/research.json \
  --start YYYY-MM-DD --end YYYY-MM-DD --fit-forecast-sha256 HASH \
  --horizon DAYS --minimum-score SCORE --budget-eur 250 > /private/forecast.json
```

Record the returned model under `holdout_plan.forecast` before evaluation.
For each candidate, include `order_terms` in its reviewed signal-day row,
with `available_at`, `fee_schedule`, `monthly_turnover_eur`, `buy_costs`
and `sell_costs`. The holdout checks costs as of the cutoff, admits only
openings within the quoted entry range, and caps the purchase at the
planned cash quantity. The result records the exact forecast digest.
Promotion requires the matching model under `promotion.forecast` plus the
existing independent review and held-out performance gates.

The Xetra pilot can publish one fully paid German EUR common-share idea
before market opening. It waits until the previous idea's scheduled exit
has passed. The report labels the price as a statistical forecast. Live
pilot rows need `issuer_country: "DE"` and `signal_available_at` alongside
the common listing, quote and cost fields below.

### Production buy feed

The market feed accepts an HTTPS JSON document containing `rows`. Buy
screening identifies verified listings using exchange MIC, ticker, ISIN and
currency. Reports show a qualified symbol such as `XNYS:TICKER`. A row for
the buy screen must include:

- `ticker`, `name`, `isin`, `currency`, `exchange`, `provider_symbol`,
  `security_type: "common_stock"`, `listing_status: "active"`,
  `listing_checked_at`, `quoted_at`, `price` and `fx_eur`.
- `sector`, `region`, `fundamentals_available_at`, strategy factors such as
  `fcf_yield` and `momentum_126`, plus `thesis`, `sources`, `risks`,
  `early_exit`, `downside`, `estimated_fair_value`, and optional
  `catalysts` and `valuation_method`.
- `execution_type: "fully_paid_cash_equity"`, `additional_liability: false`,
  `expense_verified: true`, `lot_size` in whole shares, `minimum_notional`
  in trading currency, `monthly_turnover_eur`, `exit_fx_scenario`, and
  `fee_schedule` with `source`, `effective`, `zero_turnover_eur`,
  `commission`, `minimum_eur`, `conversion` and `commission_basis`.
  Each of `buy_costs` and `sell_costs` must specify `half_spread`, `slippage`,
  `transaction_tax` and `exchange_fee_eur`.

OpenBB can supply provider-normalized market and fundamental inputs where
its vendor terms permit. Supply dated execution costs and listing evidence
from their relevant sources. The report uses the stated fee model, and
actual fees and availability depend on the broker selected for execution.

For monitored XTB holdings, the feed can also supply `xtb_symbol`,
`broker_status` and `broker_checked_at` alongside the quote identity and
price. Estimated sale proceeds use `corrida_monthly_turnover_eur` and the
verified XTB commission schedule. These fields are specific to XTB monitoring.

The fixed challenger ranks sector and region peers. Financials and real estate
are excluded until they have suitable valuation models. The backtest CLI requires
point-in-time inputs, future execution bars, liquidity, corporate action and
delisting treatment, historically applicable fees and an EUR total-return
benchmark. It evaluates 7, 30, 90, 180 and 365-day holds with disjoint cohorts. It
measures drawdown at cohort closes. The strategy and EUR benchmark are compared
over the full evaluation window, including periods when the strategy holds
cash. Supply the benchmark close from before the start and a close on or
before the end, within seven calendar days of each boundary. Holding-period
benchmark returns are also reported. Turnover uses actual EUR entry and exit
notionals divided by the fixed test budget. The report lists modeled execution
costs and treats a supplied delisting payout as a net settlement. Compounded
returns link independently sized cohort returns at the declared test budget.
They do not model a continuously resized account.

```sh
PYTHONPATH=src python -m pm_scraper.investment.backtest /private/dataset.json --start YYYY-MM-DD --end YYYY-MM-DD
```

For walk-forward research, add `--walk-forward` and provide a `walk_forward`
object with `minimum_train_observations` and a list of `folds`. Each fold
specifies `train_start`, `train_end`, `test_start` and `test_end` in
chronological order. The evaluator selects a strategy and horizon from
training data by net Sharpe among candidates with positive benchmark excess
and sufficient observations. It runs only that selection in the subsequent
test window and retains all training results and losing test outcomes.
Research and walk-forward runs must end before a declared frozen holdout
starts. Production promotion requires an independently reviewed frozen
evaluation using the current evaluation version.

No independent historical dataset has been supplied and no out-of-sample
performance has been established. The committed production promotion is
disabled. Valuation strategies still need suitable point-in-time financial inputs.
The separate Xetra momentum pilot uses the archived market observations and
reviewed inputs described above. Trades, portfolio values and research results are absent from
public Pages output.

## U.S. congressional leadership disclosures

Use these filings as a separate research reference. The scope covers the
House Speaker and the majority and minority floor leaders and whips of both
chambers, with documented dates of service. The reference builder matches
role tenure to the reported transaction date and tracks who owned the trade
when the filing gives that information.

- [House Clerk public financial disclosures](https://disclosures-clerk.house.gov/FinancialDisclosure)
- [House leadership history](https://history.house.gov/People/)
- [Senate public filings](https://efdsearch.senate.gov/search/home/)
- [Senate floor leaders](https://www.senate.gov/senators/majority-minority-leaders.htm)
- [Senate whips](https://www.senate.gov/about/parties-leadership/party-whips.htm)

Use privately reviewed rows from the official filings. The House generally
requires reporting within 30 days of awareness and no later than 45 days
after a reportable transaction. Senate filing and public availability can
also differ. The public disclosure use restrictions apply to this research.
Keep private source material and derived events out of commits, Pages and
unencrypted Actions artifacts. The module reads a local review file and does
not fetch from either filing portal. [House filing guidance](https://ethics.house.gov/financial-disclosure/)
[Senate filings and permitted uses](https://www.ethics.senate.gov/ethicsrules/financialdisclosure/)

The private JSON input contains `leadership` and `trades` arrays. A leadership
row has `chamber`, `bioguide_id`, `role`, `start`, `end_exclusive` and
`source`. A trade row has the same chamber and BioGuide ID, stable
`trade_id`, `trade_date`, independently documented `public_at`, actual
`observed_at`, and `filing_url`. It also records `owner` (`self`, `spouse`,
`dependent`, `joint`, or `undisclosed`), `action`, `asset_type`, `isin`,
`ticker`, `exchange`, `currency`, `security_source`,
`fully_paid_cash_equity`, and `additional_liability`. Preserve the same
trade ID across reviewed revisions. Omit a row from historical testing when
its public or observed availability cannot be supported.

```sh
PYTHONPATH=src python -m pm_scraper.investment.congress_reference /private/filings.json \
  --cutoff 2026-12-03T06:00:00+00:00 --output /private/disclosure-events.json
```

Replay by decision cutoff for a historical study. The builder applies only
amendments known at that cutoff, excludes options and other non-common
instruments, and models entry on the next U.S. session after observation in
New York time. The baseline challenger should use the same U.S. universe,
currency conversion, costs and execution window without this input.
Compare the incremental out-of-sample result in EUR before considering
any production use. Published studies of congressional trades and
post-disclosure copying give little reason to assume an advantage.
The Xetra pilot and daily report currently have no dependency on this reference.
[NBER working paper](https://www.nber.org/papers/w35041)
[Pre-specified House post-disclosure study](https://zenodo.org/records/24185824)

## Software evaluation

| Project | Decision |
| --- | --- |
| [Qlib](https://github.com/microsoft/qlib) | MIT. Useful research and walk-forward infrastructure. Sample datasets and reported benchmarks cannot validate the production universe. Its full ML stack is deferred from the daily workflow. |
| [equity-screener](https://github.com/dedlydilip/equity-screener) | Relevant value, quality and momentum reference with point-in-time patterns. S&P 500 scope and unclear reuse licence. No code incorporated. |
| [ai-hedge-fund](https://github.com/virattt/ai-hedge-fund) | MIT. Agent simulations require model and financial provider calls. No independent improvement established for this objective. |
| [TradingAgents](https://github.com/TauricResearch/TradingAgents) | Apache-2.0 metadata. Multi-agent research costs and experiment comparability make it unsuitable for the operational screening path. |
| [stock-screener](https://github.com/meet-minimalist/stock-screener) | MIT. Market scope and data assumptions differ from the XTB catalogue. Its indicators alone provide no validation of strategy returns. |
| [Investing-ML](https://github.com/Justme-Cliff/Investing-ML) | No recognised licence in upstream metadata. No code incorporated. |
| [LEAN](https://github.com/QuantConnect/Lean) | Apache-2.0. Credible independent event-driven comparator. Its runtime and market datasets add integration and data overhead. |
| [OpenBB](https://github.com/OpenBB-finance/OpenBB) | Provider integration reference. Upstream licensing varies by component and source data terms still apply. Deferred until licensed feed selection. |
| [stockidea](https://github.com/lokwkin/stockidea) | AGPL-3.0. Agent-led experimentation offers no demonstrated out-of-sample advantage for the target portfolio. |
| [Zipline](https://github.com/stefan-jansen/zipline-reloaded) | Apache-2.0. Candidate for independent execution cross-checks once point-in-time data is available. |
| [exchange_calendars](https://github.com/gerrymanoim/exchange_calendars) | Apache-2.0. Used for MIC-specific dates and holiday reminders. Broker restrictions still require separate evidence. |
| [Tesseract](https://github.com/tesseract-ocr/tesseract) and [ExcelJS](https://github.com/exceljs/exceljs) | Reused through Tesseract.js and ExcelJS for browser-only OCR and XLSX parsing. The Pages build pins npm dependencies. |

The upstream metadata and project coverage were checked on 2026-12-01.
Upstream performance figures do not establish future returns in the production universe.

## Operating cost and current verification

The repository code uses no paid AI. GitHub public repository Actions and Pages,
and a Supabase free-tier project, can cover development and small-scale use
subject to current quotas. Data licensing and production backup retention
may introduce costs. No paid services were activated.

Verified locally with a live OMI PDF and a disposable PostgreSQL 16 database.
Automated tests cover owner isolation, fractional purchases, exact duplicate
statement rows, reversals, partial sales, alert closure and email fallback.
Production authentication, actual files from XTB, independent strategy results,
and broker-specific calendar validation remain pending.

## Encrypted backups and recovery

1. Apply `supabase/investment-backup-role.sql` once after the database migrations.
   Create a dedicated PostgreSQL login and grant it
   `corrida_investment_backup` with membership inheritance. The group has
   read access to the portfolio tables and their ID sequences through
   dedicated row-level policies. It has no write access or Auth grants.
2. Set `INVESTMENT_BACKUPS_ENABLED=true`, add the public age recipient as
   `INVESTMENT_BACKUP_AGE_RECIPIENT` and store the login's PostgreSQL connection
   string in `INVESTMENT_BACKUP_DSN`. Use a direct connection or session
   pooler with TLS required. Keep the age identity offline.
3. Run **Encrypted investment backup** once and check that the encrypted
   artifact is present. The job streams the portfolio dump into age and
   uploads only ciphertext. Actions retains the artifact for 30 days.

Restore into a separate private project with the migrations applied and empty
investment tables. Preserve the portfolio owner's Auth UUID using the
separate Supabase Auth backup and restore procedure. Recreate the portfolio
owner entry and daily reporter mapping before testing access. The portfolio
archive contains holdings, reversals, transaction history, preferences and
daily reports. Auth users, passwords and reporter credentials require separate
recovery. [Supabase Auth migration](https://supabase.com/kb/troubleshooting/migrating-auth-users-between-projects)

```bash
set -o pipefail
age -d -i "$AGE_IDENTITY_FILE" portfolio.dump.age >/dev/null &&
  age -d -i "$AGE_IDENTITY_FILE" portfolio.dump.age |
  pg_restore --dbname="$RECOVERY_DSN" --data-only --single-transaction --exit-on-error
```

Use the recovery project's database administrator connection for the restore.
Use the PostgreSQL major version of the backed-up database in the recovery
project and for `pg_restore`. The workflow chooses the matching dump client.
Verify the restored holdings, reversed uploads, reports, and access before
switching the dashboard or daily reporter over. CI rehearses the round
trip on synthetic data and compares all backed-up rows and identity sequences.

### Research and paper execution

The challengers cover value, quality, momentum, GARP and a combined score.
Earnings surprises, analyst revisions, event catalysts and ML predictions
remain candidates for evaluation when a point-in-time provider is available.
Use the CLI’s default research mode to compare challengers before opening the
holdout. The monthly frozen workflow evaluates a single challenger recorded
in the encrypted dataset and encrypts the output. The dataset must contain a
`holdout_plan` object with `version`, `horizon_days`, `minimum_score`,
`budget_eur`, `test_start` and `test_end`. Record the plan before evaluating
the unseen window. Use a separate base64-encoded 32-byte holdout key available
as `INVESTMENT_HOLDOUT_ENCRYPTION_KEY` in the operator's private environment
and in GitHub Actions Secrets. The Xetra compiler can write only encrypted
output:

```sh
PYTHONPATH=src python -m pm_scraper.investment.pilot_dataset /private/xetra.jsonl \
  --reviews /private/returns.json --execution-evidence /private/executions.json \
  --encrypt --output /private/holdout.enc
```

Upload the encrypted file to a private HTTPS source. Configure
`INVESTMENT_HOLDOUT_URL` and optional `INVESTMENT_HOLDOUT_TOKEN` as secrets.
Set repository variables `INVESTMENT_HOLDOUT_SHA256` to the **plaintext dataset
digest** printed by the compiler, `INVESTMENT_HOLDOUT_START`,
`INVESTMENT_HOLDOUT_END`, and `INVESTMENT_BACKUP_AGE_RECIPIENT` using the backup
recipient above. Enable with `INVESTMENT_BACKTESTS_ENABLED` only after a real
holdout is ready. The runner authenticates the envelope and verifies the
digest of the dataset in memory. It uploads only the age-encrypted result.

The encrypted Xetra result includes an `execution_ledger` covering each
counted cohort. Review the decision, entry and exit timestamps to check
non-overlap. Check the security, whole-share quantities, modeled costs,
idle cash, cash distributions, net proceeds, benchmark return and evidence
links against the pinned source dataset. The ledger records a delisting
settlement separately from an ordinary sale, including a documented zero.
The public promotion configuration can retain the result's
`execution_ledger_sha256` for the reviewer to verify. Keep the detailed
`execution_ledger` out of the public configuration, commits and logs.
To reproduce this one run locally, pass `--frozen-sha256 HASH` to the CLI.
Keep the encrypted workflow result and review the dataset’s independence,
point-in-time coverage, survivorship and execution assumptions. If promoting
a strategy manually, record the reviewed workflow result as
`promotion.evidence.evaluation` after removing the private ledger rows.
Record the report reference as
`promotion.independent_test_report`. For broker-independent buys set `universe: "market"` in both the dataset and
the predeclared holdout plan. The promotion checks reject an XTB-scoped
result, research runs, reported execution issues, and changes to the strategy,
horizon, date range, score threshold or cash budget. The workflow never
activates a strategy. Code changes and portfolio-level assumptions still
require independent review.
Rows must specify the point-in-time cash-equity eligibility fields below and
the then-applicable `quantity_step` and `minimum` in the trading currency.
Historical fee schedules must specify their documented `commission_basis`
as `excess_only` or `full_order` for the order crossing the monthly threshold.
The entry size uses the same cash-and-fee budget rule as live recommendations.
Cohort returns include unused budget as idle cash. A terminal bar can declare
`delisting_settlement: true` and a documented
`net_settlement_eur_per_share` (including zero). That event closes the position
at the settlement timestamp when it precedes the planned exit. A missing bar
does not establish a settlement. Benchmark levels must still cover the cohort’s
entry and settlement dates.

Optional `paper_bars` in the daily feed maps the recommendation symbols to arrays of session
opening observations. The simulator uses archived recommendations, first
available openings inside the recorded entry range, accepted liquidity and
identity, and planned exits. Bars carry `open_at`, `isin`, `currency`,
`price`, `fx_eur`, `liquidity_ok`, `buy_cost_eur`, `sell_cost_eur` and
`net_distributions_eur_per_share`. The current paper model uses independently
sized lots and a 366-day recommendation window. Its results cannot enter the
actual ledger or the sell engine. The dashboard initially reads 60 recent
reports. In **Historical recommendations**, select a report date to retrieve
earlier recommendations. Each recommendation links to a private view showing
its recorded thesis, financial inputs, valuation assumptions, entry and exit
conditions, risks and sources. Supabase checks the signed-in user's access on
every read. The dashboard labels archived recommendations with their report
dates and shows only the current Lisbon date's record in today's buy list.

### Cash-only buy eligibility

A buy requires verified active common-stock listing evidence with
`execution_type: "fully_paid_cash_equity"` and `additional_liability: false`.
This excludes CFDs, margin, short positions, derivatives and any instrument
with possible additional capital calls or holding liabilities. The indicative
quantity uses the upper entry price plus applicable estimated entry costs
and stays within the configured cash budget.
