# Reading eTiketti's Cloudflare-fronted sites with a headless browser

What was served to which client on 2026-11-29, all from one ordinary home connection in
Finland. The decision this fed is in
[docs/archive/2026-09-providers.md](../archive/2026-09-providers.md), "The Cloudflare-fronted
local eTiketti sites are read by a headless browser (2026-11-29)". The open item is in
[IDEAS.md](../../IDEAS.md). No page body is kept anywhere: sizes, titles and headers only.

## Findings

1. **urllib refused, 12:16Z.** The local run committed as `c1deab8897`
   (`logs/run-etiketti-local.log`): 13 of the 14 local eTiketti sites answered
   `common.fetch` with `HTTP Error 403` and `Server: cloudflare`, three attempts each.
   `haapamaenelokuvat.fi`, served by nginx and not fronted, read 9 showtimes. The local run
   at 06:19Z had read all 14.
2. **A browser served, 11:48Z to 11:53Z.** Read by the coordinating session, outside this
   repository: Playwright 1.62 Chromium with the Leffavuoro user agent, scripts on, no
   stealth, `navigator.webdriver` true, loaded `https://www.kotkanleffat.fi/elokuvat/ohjelmistossa`
   headless with status 200, no challenge page and 85 links. curl over HTTP/2 to the same URL
   got 403 with `cf-mitigated: challenge`.
3. **Scripts off, documents only, 12:30:57Z.** Playwright 1.62.0, headless Chromium,
   user agent `Leffavuoro/1.0 (+https://leffavuoro.fi)`, `java_script_enabled=False`, every
   request but the document aborted. The listing on `www.kotkanleffat.fi`: 200,
   `Server: cloudflare`, no `cf-mitigated`, titled "Elokuvat - Ohjelmistossa nyt", 40,955 B,
   11 film links, one document request, 30 other requests aborted, 0.16 s.
4. **A film page the same way, 12:31:09Z, 5 s later.** `/elokuvat/3384/billie-maailmojen-valissa-englanniksi`:
   200, 19,388 B. `etiketti.parse_movie` read two rows from it (Trio 123, SALI 2, 30.11. and
   1.12. at 16.30, 13 EUR), the title, 109 minutes and `EN-A, FI-S, SV-S`, with nothing
   skipped; the listing read gave its film container and both registered venues. The page
   carries a YouTube iframe whose document request this probe let out; the transport fails
   every document that is not the main frame's.
5. **A Playwright route never sees a redirect hop.** Local server, Chromium and WebKit: a
   302 from `/a` to `/b` reached `/b` without the route handler being called for it. With
   Chromium's DevTools `Fetch` domain enabled at the request stage, the hop pauses before it
   is sent and can be failed; `Network.setBlockedURLs` with `http://*` did not stop an
   https-to-http hop. So the transport decides requests over `Fetch`.
6. **The first run through the transport, 12:40:04Z to 12:41:09Z.** `run.py etiketti --half
   local`, sites read one after another as `run.SHARED_UPSTREAMS` sets. Kotkan Leffat read in
   full: 73 showtimes, 19 films, both venues. Its rows equal the 06:10Z urllib read field for
   field, except four screenings that had started in between and `img`, which the poster step
   rewrites after a run. Savon Kinot's listing and film pages were served until film 221,
   which answered `429` with `cf-mitigated: challenge`, `Server: cloudflare`, 6,018 B titled
   "Just a moment...". Each of the next eleven sites answered its listing the same way. Every
   challenged site failed on that one response, with nothing retried. Haapamäki read by
   urllib. The run log counted 51 documents served across the three sites read; the clean
   urllib run `1252c0a658` counted 253 for all 14.
7. **Apex hosts redirect in the browser.** The same run attempted `www.` hosts for five
   apex bases: kotkanleffat.fi, biogrand.fi, ihmekompleksi.fi, kino123.fi and studio123.fi.
   Whether each page costs a redirect hop, or Chromium caches a permanent redirect after the
   first, was not measured.
8. **A GitHub runner is refused both ways, about 12:35Z.** Measured by the coordinating
   session: the 13 Cloudflare-fronted hosts answered 403 with `cf-mitigated: challenge`,
   titled "Just a moment...", to `common.fetch` and to a scripts-off Chromium carrying the
   Leffavuoro user agent alike. The route is of use from an ordinary connection only, so
   the declared sites stay on the local half.
9. **How far a streamed body runs past the cap.** Loopback, 2026-11-29, a chunked answer
   in 64 KiB pieces with no Content-Length. Chromium reported the body in batches and the
   first was 1,048,576 B in 10 of 10 runs at caps from 1 kB to 1 MB; the page closed on it.
   By then the server had written 5.2 to 7.9 MB into its socket and Chromium's read-ahead.
   `common.fetch` reads at most the cap plus one 64 KiB chunk, by its code; against the
   same server 0.46 to 0.52 MB was written into the socket, five runs. The batch size is
   Chromium's: none of the five DevTools methods the route may call reads a body in smaller
   pieces, so the bound is one batch past the cap in what Chromium holds, and nothing past
   the cap reaches Python.
10. **A bare ERR_ABORTED, the maintainer's wrapper run at 14:53Z.** Its
   `logs/run-etiketti-local.log`: Kotkan Leffat and Savon Kinot read in full, 64
   documents, then 11 sites failed with `Page.goto: net::ERR_ABORTED` and no status or
   header. Reproduced on a local server the same day: a response carrying `Critical-CH`
   makes Chromium send the same request again with the client hints it names, and the
   navigation gate refused that repeat as an unasked navigation, which gave the identical
   line with one request at the server. A 429 with `cf-mitigated: challenge` and
   `Critical-CH` did the same; without `Critical-CH` the challenge was recognised. With
   the gate off the server saw the repeat, carrying `sec-ch-ua-arch`. Since then a
   challenge is judged on the response headers, the one repeat is let through before any
   body, and a failed navigation names what the server answered.
11. **Both browser runs were challenged at about the same count.** 51 documents in 65 s at
   12:40Z and 64 in about 95 s at 14:53Z, each right after two sites, with
   `etiketti.fetch_site`'s 1.2 s pause between requests. The clean urllib run `1252c0a658`
   sent 253 at that pace, before the front tightened at about 12:00Z.
12. **How Cloudflare counts.** Its rate limiting rules count requests per client over a
   period of 10 s to 1 h and then apply their action for a mitigation timeout at least as
   long as the period: developers.cloudflare.com/waf/rate-limiting-rules/parameters/,
   read by the coordinating session on 2026-11-29.
13. **Kino Marilyn joined the front, 2026-11-29.** On the cloud half `www.kinomarilyn.fi`
   answered `403` with `Server: cloudflare` from the 18:35Z run on, two runs in a row
   (`logs/run-etiketti.log` at `6fee9059de` and `b0a47dfe44`); the 15:00Z run at
   `185879ebfc` read 37 showtimes. Measured by the coordinating session at 23:25Z from the
   home connection: `common.fetch` got `403` with `cf-mitigated: challenge`, and
   `etiketti.fetch_site` through the browser read 35 showtimes for `ma-loviisa`. Read on
   2026-11-30: `www.kinomarilyn.fi` is a CNAME to `customers.etiketti.app` on Cloudflare
   addresses, as `www.savonkinot.fi` is to `proxy-fallback.etiketti.app`; the apex
   `kinomarilyn.fi` resolves to 37.27.133.175, as `kotkanleffat.fi` does.
14. **Kino Iiris joined the front, 2026-12-03.** On the cloud half `kinoiiris.com` answered
   `403` with `Server: cloudflare` five runs in a row (`logs/run-etiketti.log` at
   `e168565183` through `f4dd54f0ce`); the run at `6dbca0bdab` read 39 showtimes. Measured by
   the coordinating session at 12:12Z on 2026-12-04 from the home connection:
   `common.fetch` got `403` with `cf-mitigated: challenge`, and `etiketti.fetch_site`
   through the browser read 32 showtimes for `ki-lahti`. Read on 2026-12-04: the apex
   `kinoiiris.com`, the host every committed log names, resolves to 37.27.133.175, and
   `www.kinoiiris.com` is a CNAME to `customers.etiketti.app` on Cloudflare addresses.
15. **Bio Rex Kokkola joined the front, 2026-12-04.** On the cloud half `www.biorex.org`
   answered `403` with `Server: cloudflare` in the runs at `52df568bd2` and `cc87c8b4ac`; the
   run before them read 32 showtimes. Measured by the coordinating session at 20:25Z from the
   home connection: `etiketti.fetch_site` through the browser read 28 showtimes for
   `bx-kokkola`. Read the same day: `www.biorex.org` is a CNAME to `customers.etiketti.app` on
   Cloudflare addresses and the apex resolves to 37.27.133.175. `biorex.fi`, the host of the
   separate `biorex` module, resolves to 94.237.11.167 and read normally in the same runs.
16. **Kino Kaustinen joined the front, 2026-12-04.** On the cloud half `kinokaustinen.fi`
   answered `403` with `Server: cloudflare` in the same two runs; the run before them read 4
   showtimes. The coordinating session's browser read at 20:25Z gave 3 showtimes for
   `ka-kaustinen`. The apex, the host its base and both logs name, resolves to 37.27.133.175,
   and `www.kinokaustinen.fi` is a CNAME to `customers.etiketti.app` on Cloudflare addresses.
17. **The front refuses the browser route, from 2026-12-06.** Every local run from 02:13
   Helsinki time that day (`d2143e2ce5`, 24 runs to 2026-12-12) ended `exit=1` on its first
   request: `www.kotkanleffat.fi` answered `403` with `Server: cloudflare`, one attempt, and
   the other 16 were held back by the front stop. The last full read was `19b692f85d`,
   2026-12-05 20:37. A headless probe from the home connection to `www.savonkinot.fi` on
   2026-12-06 at 20:15Z, by the coordinating session, met the same challenge.

## Inferences

- The 403 of finding 1 keys on urllib's connection, not on the user agent: the browser
  carrying the same string was served (findings 2 to 4).
- eTiketti's challenge responses carry `Critical-CH`. Inferred from finding 10, which gives
  the wrapper's exact line only with that header; their headers were not read.
- A rate rule near 50 to 60 requests a minute on the shared front, counted across its hosts,
  from findings 11 and 12. Not established: the period and the limit were not read anywhere.
- The 429 challenge of finding 6 is a second rule, applied to the browser too, after a few
  dozen requests across the shared edge. eTiketti's local hosts already answered urllib with
  429s on film pages from 2026-11-25 when read eight at a time. Not verified: what it counts,
  over what window, and whether it was this address's earlier requests today that tipped it.

## Open questions

- Whether a later local run at the normal cadence is served throughout: no, from
  2026-12-06 (finding 17), at the first request rather than after a count.
- Whether a GitHub runner could use the route: no, as of finding 8.
- The rule's real period and limit. Requests to the front now go out 5 s apart, 12 a
  minute (`run.FRONT_GAP`). If the next run reads all 17 with no challenge, a rule near 50
  to 60 a minute fits. A challenge later in the sequence, at a count the log names, means a
  longer period or a lower limit, and that count bounds it.

## Implementation status

`common.browser_session` is the route; the 17 Cloudflare-fronted local sites declare
`"transport": "browser"` in `etiketti.SITES`, and Haapamäki stays on urllib. Since the same
day a challenge stops the later sites behind the same front (`run.CHALLENGE_FRONTS`) on a
shared upstream before they send anything (`run.stop_at_challenge`); Haapamäki, on that
upstream behind nginx, is read regardless. Requests to that front go out at least 5 s apart,
measured from when each one leaves and across its sites, so about 310 requests take about 26
minutes against about 7 before; nothing in `run.py` bounds the local half's time, and the
wrapper's step has no timeout. All 17 are parked since 2026-12-12 with the route kept in
place (finding 17); next step: none in this repository until eTiketti answers the
maintainer, then unpark one site and read its next local run.
