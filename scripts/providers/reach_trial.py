#!/usr/bin/env python3
"""Can a GitHub runner read these local-half sites? One request each per cloud run.

Stdlib only.

    python3 scripts/providers/reach_trial.py --tally    # per site, from the committed log
    python3 scripts/providers/reach_trial.py --read     # one read of each, from here

Started 2026-11-29 on the maintainer's word ("yes, trial the nine on cloud"). These sites
were routed local because runner addresses were refused before, and one good read from one
runner that day clears nothing. So `run_cloud.py --where cloud` reads each candidate's first
listing request once per run and writes one line per candidate to `logs/reach-trial.log`.
Nothing is published: no venue file, no `data/` write, no `where=` change. The finding and
the end condition are in `docs/research/runner-challenges.md` and `IDEAS.md`.

**Exactly one request.** `tries=1`, no validator cache (a 304 would hide the answer), and a
redirect is not followed but recorded, so a candidate costs one request per run whatever
the host does. The request is the adapter's own first one, built from its `SITES` entry and
constants; `tests/test_reach_trial.py` drives each adapter's `fetch_site` and fails if the
two differ.

**Never a failure.** The log is not named `run*.log`, so `scripts/check_runs.py` never
reads it: a refused candidate is the finding this trial exists to record, and it must not
turn the cloud run or the Check run logs workflow red. A probe's own `[http]` line is
dropped rather than replayed into any module's log, and an exception in a probe becomes
its `error` line.

**The same pacing as any site.** A probe joins the cloud pool's host groups through the
hosts its site declares, is read on that group's thread after the group's own sites, and
claims its host with `common.reading`, so it never reads a host another site is reading.

To end the trial, empty CANDIDATES: no probe is built, no request is made and the log is no
longer rewritten, so its last committed version stays as the record.
"""
import argparse
import collections
import datetime
import importlib
import pathlib
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from zoneinfo import ZoneInfo

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common              # noqa: E402
import registry            # noqa: E402
import run                 # noqa: E402

STARTED = "2026-11-29"
# Eight of the nine local-half sites one runner read with a 200 and content at about 12:35Z
# on 2026-11-29. Finnkino and the Cloudflare-fronted eTiketti hosts were refused that day.
# Cinema Sheryl is left out: its listing URL answers 302 to a language path on the same
# host (read 2026-11-29), so the adapter's read is two requests and no single one is it.
CANDIDATES = ("elavienkuvien", "engel", "haapamaki", "heureka", "huvimylly", "kinoakseli",
              "kinohuovi", "regina")
# Proposed end condition: after this many cloud runs a site with no refusal moves to
# `where="cloud"` and a site with any refusal stays local.
RUNS_WANTED = 40

REPO = HERE.parents[1]
LOG_NAME = "reach-trial.log"
SCOPE = "reach-trial"
DEADLINE = 60               # seconds for one probe, request and body together
FI = ZoneInfo("Europe/Helsinki")

Request = collections.namedtuple("Request", "url headers data timeout marker")


def _listing(site):
    return site["base"].rstrip("/") + site["listing"]


def _holds(check, page):
    """-> whether `check(page)` returns without raising and with something not None."""
    try:
        return check(page) is not None
    except Exception:
        return False


# One builder per module: the adapter's first request and the check its own code applies to
# that answer before reading it as the listing. Each marker is true of a populated listing
# and of the site's own empty state alike, so an empty week is not read as a refusal.
def _elavienkuvien(mod, site, today):
    return Request(_listing(site), dict(common.TEXT_HEADERS), None, 30,
                   lambda p: bool(mod.LIFTS_RE.search(p)))


def _engel(mod, site, today):
    return Request(mod.URL, dict(common.TEXT_HEADERS), None, 30, lambda p: mod.usable(p)[0])


def _etiketti(mod, site, today):
    # The path and headers are literals inside etiketti.fetch_site and etiketti.get, so they
    # are retyped here and the test holds them to what the adapter sends.
    return Request(site["base"] + "/elokuvat/ohjelmistossa",
                   {"user-agent": common.UA, "accept-language": "fi-FI,fi;q=0.9",
                    "accept": "text/html,application/xhtml+xml"}, None, 30,
                   lambda p: bool(mod.LISTING_CONTAINER_RE.search(p)))


def _heureka(mod, site, today):
    return Request(mod.BASE + mod.CALENDAR, dict(mod.HEADERS), None, 40,
                   lambda p: _holds(mod.calendar_arrays, p))


def _huvimylly(mod, site, today):
    return Request(_listing(site), dict(common.TEXT_HEADERS), None, 30,
                   lambda p: _holds(mod.content, p))


def _kinoakseli(mod, site, today):
    # kinoakseli.fetch_page's own test, which is inline there.
    return Request(mod.URL, dict(common.TEXT_HEADERS), None, 30,
                   lambda p: len(p) >= 5000 and "sgcaptcha" not in p)


def _kinohuovi(mod, site, today):
    return Request(_listing(site), dict(common.TEXT_HEADERS), None, 30,
                   lambda p: bool(mod.CARD_RE.search(p)))


def _regina(mod, site, today):
    # A POST, because the adapter's first request is one: the theme endpoint the programme
    # page itself calls, read-only, with the first window's start date as the body.
    return Request(mod.SCHEDULE,
                   {**mod.HEADERS, "content-type": "application/x-www-form-urlencoded"},
                   f"getShowtimesMovies={today.isoformat()}".encode("ascii"), 40,
                   lambda p: not mod.challenged(p))


BUILDERS = {"elavienkuvien": _elavienkuvien, "engel": _engel, "etiketti": _etiketti,
            "heureka": _heureka, "huvimylly": _huvimylly, "kinoakseli": _kinoakseli,
            "kinohuovi": _kinohuovi, "regina": _regina}


class _Status(urllib.request.BaseHandler):
    """Keeps the status and headers of the one response, 2xx included: `common.fetch`
    returns only the body, and a 202 challenge is a 2xx."""
    handler_order = 900         # before HTTPErrorProcessor, which raises on non-2xx

    def __init__(self):
        self.status = self.headers = None

    def http_response(self, req, response):
        self.status, self.headers = response.status, response.headers
        return response

    https_response = http_response


class _NoRedirect(common.NoDowngradeRedirect):
    """A redirect is recorded as the answer rather than followed, so a probe is one
    request. urllib raises the 3xx as an HTTPError when this returns None."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _value(headers, name):
    """One response header as a log token: no spaces, at most 60 characters, "-" if absent."""
    v = (headers.get(name) if headers is not None else None) or ""
    return re.sub(r"[^\w.:/()+-]", "_", " ".join(str(v).split()))[:60] or "-"


def _refused(status, headers, marker_absent=False):
    return " ".join([f"refused status={status}"]
                    + (["marker=absent"] if marker_absent else [])
                    + [f"server={_value(headers, 'Server')}",
                       f"cf-mitigated={_value(headers, 'cf-mitigated')}",
                       f"sg-captcha={_value(headers, 'sg-captcha')}"])


def _redirected(status, headers, url):
    """A 3xx is its own outcome: the path moved, which says nothing about whether the
    runner is let in. Where it points is logged as the same host or another, not as a URL."""
    loc = (headers.get("Location") if headers is not None else None) or ""
    to = urllib.parse.urlsplit(urllib.parse.urljoin(url, loc)).netloc.lower()
    where = ("none" if not loc else
             "same-host" if to == urllib.parse.urlsplit(url).netloc.lower() else "other-host")
    return f"redirected status={status} to={where} server={_value(headers, 'Server')}"


def _kind(e):
    """-> the exception's type, with the wrapped one for a URLError."""
    reason = getattr(e, "reason", None)
    if isinstance(e, urllib.error.URLError) and isinstance(reason, BaseException):
        return f"{type(e).__name__}({type(reason).__name__})"
    return type(e).__name__


def _stamp():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


class Probe:
    """One candidate's one request, and the line it earned."""

    def __init__(self, pid, site, request, hosts):
        self.pid, self.site, self.request, self.hosts = pid, site, request, tuple(hosts)
        self.label = f"{SCOPE}/{pid}"
        self.line = None

    def _outcome(self):
        r, seen = self.request, _Status()
        try:
            body = common.fetch(r.url, headers=r.headers, data=r.data, tries=1,
                                timeout=r.timeout, cache=False,
                                opener=common.make_opener(seen, _NoRedirect))
        except urllib.error.HTTPError as e:
            if 300 <= e.code < 400:
                return _redirected(e.code, e.headers, r.url)
            return _refused(e.code, e.headers)
        if seen.status != 200:
            return _refused(seen.status, seen.headers)
        try:
            found = bool(r.marker(body.decode("utf-8", "replace")))
        except Exception:
            found = False
        return "ok" if found else _refused(seen.status, seen.headers, marker_absent=True)

    def read(self, rec=None, deadline=DEADLINE):
        """Make the request and keep one line. Never raises an ordinary exception.

        Anything the request prints, `common.fetch`'s `[http]` line included, is captured
        and dropped when `rec` is given: the trial line already says what it would.
        """
        if rec is not None:
            rec.capture()
        try:
            with common.accounting(SCOPE), common.reading(self.label), \
                    common.site_deadline(deadline):
                outcome = self._outcome()
        except Exception as e:
            outcome = f"error {_kind(e)}"
        finally:
            if rec is not None:
                rec.release()
        self.line = f"{_stamp()} {self.pid} {outcome}"
        return self.line


class Trial:
    """This run's probes, and the lines for candidates that could not be built."""

    def __init__(self, candidates=CANDIDATES, fold=None, today=None):
        fold = fold or {}
        today = today or datetime.datetime.now(FI).date()
        self.candidates = tuple(candidates)
        self.probes, self.skipped = [], []
        for pid in self.candidates:
            try:
                p = registry.by_id(pid)
                if p is None:
                    raise LookupError(f"{pid} is not in the registry")
                if p.get("where") != "local" or p.get("parked"):
                    # Already read by its own half, or by nobody: a probe would add a
                    # second reader or read a site the project has set aside.
                    self.skipped.append(f"{pid} skipped not-a-live-local-site")
                    continue
                mod = importlib.import_module(p["module"])
                site = next(s for s in mod.SITES if s.get("provider") == pid)
                req = BUILDERS[p["module"]](mod, site, today)
                hosts = [fold.get(h, h) for h in run.hosts_of(site)]
                self.probes.append(Probe(pid, site, req, hosts))
            except Exception as e:
                self.skipped.append(f"{pid} skipped {_kind(e)}")

    def lines(self):
        """-> every line for this run, in candidate order. A probe never read says so."""
        stamp, by = _stamp(), {}
        for p in self.probes:
            by[p.pid] = p.line or f"{stamp} {p.pid} skipped not-reached"
        for line in self.skipped:
            by[line.split(" ", 1)[0]] = f"{stamp} {line}"
        return [by[pid] for pid in self.candidates if pid in by]

    def write(self, directory):
        """Rewrite the trial log for this run. -> its path, or None with no candidates."""
        if not self.candidates:
            return None
        path = pathlib.Path(directory) / LOG_NAME
        head = (f"# reach trial since {STARTED}: one request per candidate per cloud run. "
                f"Tally: python3 scripts/providers/reach_trial.py --tally\n")
        common.write_text_atomic(path, head + "".join(l + "\n" for l in self.lines()))
        return path

    def summary(self):
        read = sum(1 for p in self.probes if p.line)
        return (f"[cloud] reach trial: {len(self.candidates)} candidate(s), {read} read, "
                f"{len(self.skipped)} skipped, one line each in {LOG_NAME}")


def trial_for(half, fold=None):
    """-> the Trial a run of `half` makes. Only the cloud half reads candidates."""
    return Trial(CANDIDATES if half == "cloud" else (), fold)


# ---------------------------------------------------------------- the tally

LINE_RE = re.compile(r"^(\S+) (\S+) (ok|redirected|refused|error|skipped)\b ?(.*?)\s*$")


def readings(texts):
    """Every reading in these versions of the log, each once. -> [(stamp, pid, kind, rest)]

    Keyed on stamp and site, so a version committed twice counts once.
    """
    seen = {}
    for text in texts:
        for line in text.splitlines():
            m = LINE_RE.match(line)
            if m:
                seen.setdefault((m.group(1), m.group(2)), m.groups())
    return sorted(seen.values())


def tally(rows):
    """-> {pid: {"reads", "ok", "redirected", "refused", "error", "skipped", "notes"}}.

    A redirect is a read that is neither ok nor refused: the site's path moved."""
    out = {}
    for stamp, pid, kind, rest in rows:
        t = out.setdefault(pid, {"reads": 0, "ok": 0, "redirected": 0, "refused": 0,
                                 "error": 0, "skipped": 0, "notes": []})
        t[kind] += 1
        if kind != "skipped":
            t["reads"] += 1
        if kind in ("redirected", "refused", "error"):
            t["notes"].append(f"{stamp[:16]} {kind} {rest}".rstrip())
    return out


def history(path):
    """The committed versions of the trial log, oldest first. -> ([text], shallow)."""
    path = pathlib.Path(path).resolve()

    def git(cwd, *args):
        r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
        return r.stdout if r.returncode == 0 else ""

    top = git(path.parent, "rev-parse", "--show-toplevel").strip()
    if not top:
        return [], False
    top = pathlib.Path(top).resolve()       # a pathspec is read against -C's directory
    rel = path.relative_to(top).as_posix()
    shas = git(top, "log", "--format=%H", "--", rel).split()
    texts = [git(top, "show", f"{sha}:{rel}") for sha in reversed(shas)]
    return texts, git(top, "rev-parse", "--is-shallow-repository").strip() == "true"


def report(texts, shallow=False):
    """The tally as lines of text. -> [str]."""
    rows = readings(texts)
    runs = len({stamp[:16] for stamp, *_ in rows})
    head = (f"reach trial since {STARTED}: {len(texts)} committed version(s), {runs} run(s) "
            f"with a reading; the end condition asks for {RUNS_WANTED}"
            + (" (shallow clone: older versions are missing)" if shallow else ""))
    lines = [head, f"{'site':16}{'reads':>6}{'ok':>5}{'redirected':>11}{'refused':>9}"
                   f"{'error':>7}{'skipped':>9}"]
    for pid, t in sorted(tally(rows).items()):
        lines.append(f"{pid:16}{t['reads']:>6}{t['ok']:>5}{t['redirected']:>11}"
                     f"{t['refused']:>9}{t['error']:>7}{t['skipped']:>9}")
        lines += [f"    {n}" for n in t["notes"]]
    return lines


def main(argv):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--tally", action="store_true",
                      help="count the readings in the committed history of the trial log")
    what.add_argument("--read", action="store_true",
                      help="read each candidate once from this machine and print the lines; "
                           "writes nothing")
    ap.add_argument("--file", default=str(REPO / "logs" / LOG_NAME),
                    help="the trial log whose git history --tally reads")
    args = ap.parse_args(argv)
    if args.tally:
        texts, shallow = history(args.file)
        if not texts:
            print(f"no committed version of {args.file}", file=sys.stderr)
            return 1
        print("\n".join(report(texts, shallow)))
        return 0
    trial = Trial()
    for probe in trial.probes:
        probe.read()
    print("\n".join(trial.lines()))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
