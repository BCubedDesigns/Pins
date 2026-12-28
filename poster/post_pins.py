#!/usr/bin/env python3
"""Post B Cubed Designs pins to Pinterest through API v5 when they are due.

Runs hourly from GitHub Actions (.github/workflows/post-pins.yml). It reads every
batches/week*.csv (the same lists the Saturday weekly task makes), posts each pin
whose "Publish date" (UK time) has arrived and that hasn't been posted yet, and
records what it did on the repo's separate `state` branch (checked out at --state).

State files (state branch):
  posted.csv       one row per pin handled: key, publish time, result, pin id, when
  token.enc        the current Pinterest tokens, encrypted (Pinterest renews the
                   refresh token every time it is used, so it must be saved)
  log/YYYY-MM.csv  one row per pin attempt, for reading back what happened

Modes:
  run      (default) post due pins; does nothing but keep the sign-in fresh while
           config "live" is false
  dry-run  show what would be posted; no Pinterest calls except signing in
  test     post the next N upcoming pins straight away (sandbox only unless
           --force), without marking them as posted

Secrets (environment): PINTEREST_APP_ID, PINTEREST_APP_SECRET,
PINTEREST_REFRESH_TOKEN (the one from connect_pinterest.py; only used when the
state branch has no usable token, or when you replace it after reconnecting).
Never print tokens: GitHub Actions logs on a public repo are public.
"""
import argparse, base64, csv, datetime as dt, glob, hashlib, io, json, os, subprocess, sys, tempfile, time
from zoneinfo import ZoneInfo

import requests
from cryptography.fernet import Fernet, InvalidToken

UK = ZoneInfo("Europe/London")
HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
BASES = {"sandbox": "https://api-sandbox.pinterest.com/v5", "production": "https://api.pinterest.com/v5"}
POSTED_FIELDS = ["key", "publish_uk", "result", "pin_id", "done_utc", "environment", "note"]
LOG_FIELDS = ["run_utc", "mode", "environment", "key", "title", "kind", "result", "pin_id", "detail"]


class RateLimited(Exception):
    pass


def now_utc():
    return dt.datetime.now(dt.timezone.utc)


def log(msg):
    print(msg, flush=True)


# ---------------------------------------------------------------- config / pins
def load_config(path):
    cfg = {"environment": "sandbox", "live": False, "start_uk": None, "max_per_run": 15,
           "max_late_hours": 48, "max_attempts": 3, "create_missing_boards": True,
           "board_privacy": "PUBLIC", "test_pins": 2}
    with open(path, encoding="utf-8") as f:
        cfg.update({k: v for k, v in json.load(f).items() if not k.startswith("_")})
    if cfg["environment"] not in BASES:
        raise SystemExit(f"config environment must be one of {list(BASES)}")
    return cfg


def read_pins(batches_dir):
    pins = []
    for f in sorted(glob.glob(os.path.join(batches_dir, "week*.csv"))):
        with open(f, encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                t = dt.datetime.fromisoformat(r["Publish date"].strip())
                if t.tzinfo is None:
                    t = t.replace(tzinfo=UK)
                url = r["Media URL"].strip()
                pins.append({
                    "key": url + "|" + r["Publish date"].strip(),
                    "when": t,
                    "title": r["Title"].strip(),
                    "description": r.get("Description", "").strip(),
                    "link": r.get("Link", "").strip(),
                    "board": r["Pinterest board"].strip(),
                    "url": url,
                    "thumb": r.get("Thumbnail", "").strip(),
                    "video": url.lower().endswith((".mp4", ".mov", ".m4v")),
                    "source": os.path.basename(f),
                })
    pins.sort(key=lambda p: p["when"])
    return pins


def cover_seconds(thumb):
    """'00:01' or '0:00:03' or '2' -> seconds (default 1)."""
    if not thumb:
        return 1.0
    try:
        parts = [float(x) for x in thumb.split(":")]
    except ValueError:
        return 1.0
    s = 0.0
    for x in parts:
        s = s * 60 + x
    return s


# ---------------------------------------------------------------- state files
def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def append_csv(path, fields, rows):
    if not rows:
        return
    os.makedirs(os.path.dirname(path), exist_ok=True)
    new = not os.path.exists(path)
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        if new:
            w.writeheader()
        w.writerows(rows)


# ---------------------------------------------------------------- tokens
class Tokens:
    """Keeps the Pinterest tokens fresh and saved (encrypted) on the state branch."""

    def __init__(self, state_dir, base, app_id, app_secret, seed_refresh):
        self.path = os.path.join(state_dir, "token.enc")
        self.base = base
        self.app_id, self.app_secret = app_id, app_secret
        self.seed = (seed_refresh or "").strip()
        key = base64.urlsafe_b64encode(hashlib.sha256(("bcubed-pins-token-v1:" + app_secret).encode()).digest())
        self.fernet = Fernet(key)
        self.data = self._load()

    @staticmethod
    def _hash(s):
        return hashlib.sha256(s.encode()).hexdigest()[:16]

    def _load(self):
        if not os.path.exists(self.path):
            return {}
        try:
            return json.loads(self.fernet.decrypt(open(self.path, "rb").read()))
        except (InvalidToken, ValueError):
            log("Saved token could not be read (app secret changed?); falling back to the PINTEREST_REFRESH_TOKEN secret.")
            return {}

    def _save(self):
        with open(self.path, "wb") as f:
            f.write(self.fernet.encrypt(json.dumps(self.data).encode()))

    def _refresh(self, refresh_token):
        r = requests.post(self.base + "/oauth/token",
                          auth=(self.app_id, self.app_secret),
                          data={"grant_type": "refresh_token", "refresh_token": refresh_token},
                          timeout=60)
        if r.status_code != 200:
            try:
                err = r.json()
                msg = err.get("message") or err.get("error_description") or err.get("error") or r.text[:200]
            except ValueError:
                msg = r.text[:200]
            raise RuntimeError(f"token refresh failed: HTTP {r.status_code}: {msg}")
        j = r.json()
        t = int(time.time())
        self.data.update({
            "access_token": j["access_token"],
            "access_expires_at": t + int(j.get("expires_in", 2592000)),
            "refresh_token": j.get("refresh_token", refresh_token),
            "refresh_expires_at": int(j.get("refresh_token_expires_at") or (t + int(j.get("refresh_token_expires_in", 5184000)))),
            "refreshed_at": t,
            "environment_base": self.base,
        })
        self._save()  # save at once: the old refresh token may no longer work
        log("Pinterest sign-in renewed; refresh token now valid until "
            + dt.datetime.fromtimestamp(self.data["refresh_expires_at"], dt.timezone.utc).strftime("%Y-%m-%d") + ".")

    def access_token(self):
        t = int(time.time())
        d = self.data
        seed_changed = self.seed and d.get("seed_hash") != self._hash(self.seed)
        if d.get("environment_base") not in (None, self.base):
            log("Saved token is for the other Pinterest environment; using the PINTEREST_REFRESH_TOKEN secret instead.")
            self.data = d = {}
            seed_changed = bool(self.seed)
        needs = (not d.get("access_token") or seed_changed
                 or d.get("access_expires_at", 0) - t < 5 * 86400
                 or d.get("refresh_expires_at", 0) - t < 30 * 86400)
        if needs:
            if seed_changed or not d.get("refresh_token"):
                if not self.seed:
                    raise RuntimeError("no Pinterest refresh token: run connect_pinterest.py and save PINTEREST_REFRESH_TOKEN as a repo secret")
                tries = [self.seed]
                self.data["seed_hash"] = self._hash(self.seed)
            else:
                tries = [d["refresh_token"]] + ([self.seed] if self.seed and self.seed != d["refresh_token"] else [])
            last = None
            for rt in tries:
                try:
                    self._refresh(rt)
                    break
                except RuntimeError as e:
                    last = e
            else:
                raise last
        return self.data["access_token"]


# ---------------------------------------------------------------- Pinterest API
class Api:
    def __init__(self, base, tokens):
        self.base, self.tokens = base, tokens
        self.s = requests.Session()

    def _call(self, method, path, **kw):
        h = {"Authorization": "Bearer " + self.tokens.access_token()}
        r = self.s.request(method, self.base + path, headers=h, timeout=120, **kw)
        if r.status_code == 429:
            raise RateLimited(f"{method} {path}: HTTP 429")
        if r.status_code >= 400:
            try:
                j = r.json()
                msg = f"{j.get('code', '')} {j.get('message', '')}".strip()
            except ValueError:
                msg = r.text[:300]
            raise RuntimeError(f"{method} {path}: HTTP {r.status_code}: {msg}")
        return r.json() if r.content else {}

    def boards(self):
        out, bookmark = [], None
        while True:
            params = {"page_size": 250}
            if bookmark:
                params["bookmark"] = bookmark
            j = self._call("GET", "/boards", params=params)
            out += j.get("items", [])
            bookmark = j.get("bookmark")
            if not bookmark:
                return out

    def create_board(self, name, privacy):
        return self._call("POST", "/boards", json={"name": name, "privacy": privacy})

    def create_pin(self, body):
        return self._call("POST", "/pins", json=body)

    def register_video(self):
        return self._call("POST", "/media", json={"media_type": "video"})

    def media_status(self, media_id):
        return self._call("GET", f"/media/{media_id}")


def norm(name):
    return " ".join(name.split()).casefold()


class Boards:
    """Board name -> id. Pin lists can hold names cut off at 50 characters."""

    def __init__(self, api, cfg, dry):
        self.api, self.cfg, self.dry = api, cfg, dry
        self.by_name = {norm(b["name"]): b["id"] for b in api.boards()}
        self.created = []

    def id_for(self, name):
        if self.cfg["environment"] == "sandbox" and self.cfg.get("sandbox_board"):
            # The sandbox can't see the real boards but won't reuse their names, so tests all go to one board.
            name = self.cfg["sandbox_board"]
        n = norm(name)
        if n in self.by_name:
            return self.by_name[n]
        if len(name) >= 45:  # names cut off by the 50-character board-name limit
            hits = [bid for bn, bid in self.by_name.items() if bn.startswith(n)]
            if len(hits) == 1:
                return hits[0]
        if not self.cfg["create_missing_boards"]:
            raise RuntimeError(f"board not found: {name!r}")
        if self.dry:
            return "(new board)"
        b = self.api.create_board(" ".join(name.split()), self.cfg["board_privacy"])
        self.by_name[n] = b["id"]
        self.created.append(name)
        log(f"Created board {name!r}")
        return b["id"]


# ---------------------------------------------------------------- posting
PAGES = "https://bcubeddesigns.github.io/Pins/"


def download(url, dest):
    if url.startswith(PAGES):  # use the repo's own copy when it is checked out
        local = os.path.join(REPO, *url[len(PAGES):].split("/"))
        if os.path.exists(local):
            with open(local, "rb") as src, open(dest, "wb") as f:
                f.write(src.read())
            return
    with requests.get(url, stream=True, timeout=300) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1 << 20):
                f.write(chunk)


def video_media_source(api, pin, workdir):
    vid = os.path.join(workdir, "video" + os.path.splitext(pin["url"])[1].lower())
    download(pin["url"], vid)
    reg = api.register_video()
    with open(vid, "rb") as f:
        up = requests.post(reg["upload_url"], data=reg["upload_parameters"],
                           files={"file": (os.path.basename(vid), f, "video/mp4")}, timeout=600)
    if up.status_code not in (200, 201, 204):
        raise RuntimeError(f"video upload: HTTP {up.status_code}: {up.text[:200]}")
    deadline = time.time() + 600
    while True:
        st = api.media_status(reg["media_id"]).get("status")
        if st == "succeeded":
            break
        if st == "failed":
            raise RuntimeError("Pinterest could not process the video")
        if time.time() > deadline:
            raise RuntimeError(f"video still '{st}' after 10 minutes")
        time.sleep(5)
    ms = {"source_type": "video_id", "media_id": str(reg["media_id"])}
    cover = os.path.join(workdir, "cover.jpg")
    secs = cover_seconds(pin["thumb"])
    ok = subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-ss", str(secs), "-i", vid,
                         "-frames:v", "1", "-q:v", "3", cover], capture_output=True).returncode == 0
    if ok and os.path.exists(cover):
        ms["cover_image_content_type"] = "image/jpeg"
        ms["cover_image_data"] = base64.b64encode(open(cover, "rb").read()).decode()
    else:
        ms["cover_image_key_frame_time"] = secs
    return ms


def pin_body(pin, board_id, media_source):
    body = {"board_id": board_id, "title": pin["title"][:100], "description": pin["description"][:500],
            "alt_text": pin["title"][:500], "media_source": media_source}
    if pin["link"]:
        body["link"] = pin["link"]
    return body


def post_one(api, boards, pin):
    board_id = boards.id_for(pin["board"])
    with tempfile.TemporaryDirectory() as wd:
        ms = video_media_source(api, pin, wd) if pin["video"] else {"source_type": "image_url", "url": pin["url"]}
        res = api.create_pin(pin_body(pin, board_id, ms))
    return res.get("id", "")


# ---------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["run", "dry-run", "test"], default="run")
    ap.add_argument("--state", default=os.path.join(REPO, "state-branch"))
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"))
    ap.add_argument("--batches", default=os.path.join(REPO, "batches"))
    ap.add_argument("--now", help="pretend it is this UK time (testing), e.g. 2027-01-04T09:00")
    ap.add_argument("--force", action="store_true", help="allow test mode in production")
    a = ap.parse_args()

    cfg = load_config(a.config)
    env = cfg["environment"]
    base = os.environ.get("PINTEREST_API_BASE_OVERRIDE") or BASES[env]
    now = dt.datetime.fromisoformat(a.now).replace(tzinfo=UK) if a.now else now_utc()
    run_utc = now_utc().strftime("%Y-%m-%d %H:%M")
    os.makedirs(a.state, exist_ok=True)
    summary = []

    app_id, app_secret = os.environ.get("PINTEREST_APP_ID", ""), os.environ.get("PINTEREST_APP_SECRET", "")
    if not app_id or not app_secret or not (os.environ.get("PINTEREST_REFRESH_TOKEN") or os.path.exists(os.path.join(a.state, "token.enc"))):
        msg = "Pinterest secrets are not set up yet (PINTEREST_APP_ID, PINTEREST_APP_SECRET, PINTEREST_REFRESH_TOKEN)."
        if a.mode == "run" and not cfg["live"]:
            log(msg + " Nothing to do until the job is live.")
            write_summary([msg])
            return 0
        raise SystemExit(msg)
    tokens = Tokens(a.state, base, app_id, app_secret, os.environ.get("PINTEREST_REFRESH_TOKEN"))

    pins = read_pins(a.batches)
    posted_rows = read_csv(os.path.join(a.state, "posted.csv"))
    done = {r["key"] for r in posted_rows if r["result"] in ("posted", "skipped_late", "gave_up")}
    attempts = {}
    for r in posted_rows:
        if r["result"] == "error":
            attempts[r["key"]] = attempts.get(r["key"], 0) + 1

    start = dt.datetime.fromisoformat(cfg["start_uk"]).replace(tzinfo=UK) if cfg.get("start_uk") else None
    late_limit = now - dt.timedelta(hours=cfg["max_late_hours"])

    if a.mode == "test":
        if env == "production" and not a.force:
            raise SystemExit("test mode posts real public pins in production; add --force if you mean it")
        upcoming = [p for p in pins if p["when"] > now]
        due = [next((p for p in upcoming if not p["video"]), None), next((p for p in upcoming if p["video"]), None)]
        due = [p for p in due if p][: max(1, cfg["test_pins"])]
        late = []
    else:
        cand = [p for p in pins if p["when"] <= now and p["key"] not in done and (start is None or p["when"] >= start)]
        late = [p for p in cand if p["when"] < late_limit]
        due = [p for p in cand if p["when"] >= late_limit]

    left_ahead = sum(1 for p in pins if p["when"] > now and p["key"] not in done)
    last_planned = pins[-1]["when"].astimezone(UK).strftime("%a %d %b %H:%M") if pins else "none"

    if a.mode == "run" and not cfg["live"]:
        tokens.access_token()  # keep the sign-in alive while waiting to go live
        msg = (f"Not live yet (config live=false, {env}). Sign-in checked and kept fresh. "
               f"{len(due)} pins would be due now; pins planned up to {last_planned}.")
        log(msg)
        write_summary([msg])
        return 0

    api = Api(base, tokens)
    boards = Boards(api, cfg, dry=(a.mode == "dry-run"))
    new_posted, new_log, failures = [], [], 0

    for p in late:
        new_posted.append({"key": p["key"], "publish_uk": p["when"].isoformat(), "result": "skipped_late", "pin_id": "",
                           "done_utc": run_utc, "environment": env, "note": f"more than {cfg['max_late_hours']}h late"})
    if late:
        summary.append(f"Skipped {len(late)} pins more than {cfg['max_late_hours']} hours late (was the job switched off?).")

    batch = due[: cfg["max_per_run"]]
    if len(due) > len(batch):
        summary.append(f"{len(due) - len(batch)} more due pins left for the next run (max {cfg['max_per_run']} per run).")

    for p in batch:
        kind = "video" if p["video"] else "image"
        entry = {"run_utc": run_utc, "mode": a.mode, "environment": env, "key": p["key"], "title": p["title"], "kind": kind}
        if a.mode == "dry-run":
            bid = boards.id_for(p["board"])
            new_log.append({**entry, "result": "would_post", "pin_id": "", "detail": f"board {p['board']} ({bid})"})
            log(f"would post {kind}: {p['when'].astimezone(UK):%d %b %H:%M} {p['title']} -> {p['board']}")
            continue
        try:
            pid = post_one(api, boards, p)
            log(f"posted {kind}: {p['title']} (pin {pid})")
            new_log.append({**entry, "result": "posted", "pin_id": pid, "detail": ""})
            if a.mode == "run":
                new_posted.append({"key": p["key"], "publish_uk": p["when"].isoformat(), "result": "posted", "pin_id": pid,
                                   "done_utc": run_utc, "environment": env, "note": ""})
        except RateLimited as e:
            log(f"rate limited, stopping this run: {e}")
            new_log.append({**entry, "result": "rate_limited", "pin_id": "", "detail": str(e)})
            summary.append("Pinterest said 'too many requests'; the rest will go next run.")
            break
        except Exception as e:  # one bad pin must not stop the others
            failures += 1
            n = attempts.get(p["key"], 0) + 1
            result = "gave_up" if n >= cfg["max_attempts"] else "error"
            log(f"FAILED {kind}: {p['title']}: {e} (attempt {n}/{cfg['max_attempts']})")
            new_log.append({**entry, "result": result, "pin_id": "", "detail": str(e)[:300]})
            if a.mode == "run":
                new_posted.append({"key": p["key"], "publish_uk": p["when"].isoformat(), "result": result, "pin_id": "",
                                   "done_utc": run_utc, "environment": env, "note": str(e)[:200]})

    if a.mode == "run":
        append_csv(os.path.join(a.state, "posted.csv"), POSTED_FIELDS, new_posted)
    append_csv(os.path.join(a.state, "log", now_utc().strftime("%Y-%m") + ".csv"), LOG_FIELDS, new_log)

    ok = sum(1 for r in new_log if r["result"] == "posted")
    head = {"run": f"Posted {ok} of {len(batch)} due pins ({env}).",
            "dry-run": f"Dry run: {len(batch)} pins would be posted now ({env}).",
            "test": f"Test: posted {ok} of {len(batch)} pins ({env}); not marked as posted."}[a.mode]
    summary.insert(0, head)
    if boards.created:
        summary.append("New boards created: " + ", ".join(boards.created))
    summary.append(f"{left_ahead} pins still to come; planned up to {last_planned}.")
    if pins and (pins[-1]["when"] - now) < dt.timedelta(days=3):
        summary.append("WARNING: fewer than 3 days of pins left. Has the Saturday weekly task run?")
    for line in summary:
        log(line)
    write_summary(summary + [""] + [f"- {r['result']}: {r['title']}" + (f" ({r['detail']})" if r['detail'] else "") for r in new_log])
    return 1 if failures else 0


def write_summary(lines):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    sys.exit(main())
