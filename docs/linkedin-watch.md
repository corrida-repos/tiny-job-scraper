# Watch LinkedIn hiring posts

The standalone watch searches your current PM and data employer lists for people
in recruiting, HR, talent acquisition, and hiring-manager roles. It then
reads those people's LinkedIn timelines and finds posts containing both a hiring
phrase and a relevant job term. It uses public profile results returned by
[HarvestAPI](https://docs.harvestapi.io/linkedin-api-reference/leads/search-leads.md).
It does not search LinkedIn Jobs or change your LinkedIn account.

## Discover people

Install `requirements-actions.txt` in your Python environment and set
`HARVEST_API_KEY` through your shell or job runner's secret settings. HarvestAPI
meters searches and timeline requests. Start with one or two companies to
measure coverage and usage before searching the full watchlist.

From the repo root, run:

```sh
mkdir -p data
PYTHONPATH=src python -m pm_scraper.linkedin_watch discover \
  --company Mindera --company Bosch > data/linkedin-people.json
```

Omit `--company` to search both lists. Repeat `--hiring-title` to replace the
default titles with your own. The output lists people and reports coverage by
company. A search can return zero people, incomplete results, or a request for
a company URL. LinkedIn profile visibility, provider coverage, and the titles
used for discovery limit who can be found.

If company-name search is ambiguous, supply an explicit mapping. For example,
put these entries in `data/linkedin-companies.json` and pass
`--company-urls data/linkedin-companies.json` to discovery:

```json
{
  "Mindera": "https://www.linkedin.com/company/mindera-world",
  "Bosch": "https://www.linkedin.com/company/bosch-portugal"
}
```

Check the output before using it as your active watchlist. The tool uses the
PM criteria's saved title families and Portuguese aliases for PM employers
and built-in data engineering keywords for data employers. Edit a person's
`role_keywords` to refine their matches. Set a top-level `hiring_keywords`
array to replace the default hiring phrases. Rerun discovery periodically to
find new staff and update the watched profiles.

## Scan and send alerts

Preview matches as one JSON record per line:

```sh
PYTHONPATH=src python -m pm_scraper.linkedin_watch scan \
  --config data/linkedin-people.json
```

For email, set `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` in the runner's secret
settings and append `--send-to YOUR_EMAIL`. Schedule that command on a
persistent machine at the interval you want, for example hourly. Keep
`data/linkedin-watch.sqlite3` on that machine between runs. It records
deliveries so the same post is emailed once per recipient, even when scans
overlap. The default lookback is 48 hours and can be set with `--lookback-hours`.
A scan can return exit status 1 when a profile could not be fully checked.
Alert timing depends on the scan interval and when the provider sees the post.
