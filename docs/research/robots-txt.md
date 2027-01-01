# robots.txt at the hosts the pipeline reads

Read 2027-01-01 from the local machine, one request per host. Parked providers were not
asked. Cloudflare's verified bots page (read 2027-01-01) asks a bot to obey robots.txt and
crawl directives.

## Findings

- 545 page requests of one run of both halves, on 76 hosts, were checked against the rules.
  One was disallowed: Ritz Vaasa's event list, by `Disallow: /*?`.
- None of the 26 picture hosts disallowed a picture the run found.
- `Crawl-delay`: 3 seconds at ritz.fi and www.kinolaika.fi, 10 at kaupunginosat.fi, 2 at one
  picture host.
- `www.finnkino.fi`, `digital-api.finnkino.fi` and `film-cdn.moviexchange.com` answer 403 for
  the file. RFC 9309 reads a 4xx as no rules.
- `api.espoo.fi` answers 503 on every path it does not serve, so it is in
  `common.ROBOTS_EXEMPT`. `api.hel.fi` and `johku.com` redirect the file to a home page,
  which counts as no file.
- Ritz's category page names its event ids in `tribe-events-view-data`, and
  `/wp-json/tribe/events/v1/events/{id}` answers the object the list route answers. Both are
  allowed. 10 of 10 screenings matched the list route's in start, title, link and price.

## Limits

- The rules were matched against one day's addresses. A rule a site adds later stops that
  address, and the run log names the rule.
- A 5xx or no answer for the file, three times, means nothing is read from the host in that
  run, as RFC 9309 asks.

## Status

In `scripts/providers/robots.py` and `common.obey_robots` since 2027-01-01.
