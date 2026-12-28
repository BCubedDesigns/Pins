# Pinterest posting job

Posts the pins in `batches/week*.csv` to Pinterest through the official API, at each pin's "Publish date" (UK time). It runs every hour on GitHub (`.github/workflows/post-pins.yml`), so Ben's PC doesn't need to be on.

- **What gets posted:** every pin whose publish time has arrived, that hasn't been posted, and that is at or after `start_uk` in `config.json`. At most `max_per_run` per hour. Pins more than `max_late_hours` late are skipped (recorded as `skipped_late`). A pin that fails is retried on the next two runs, then recorded as `gave_up`.
- **Where to check what happened:** the `state` branch: `posted.csv` (one row per pin) and `log/YYYY-MM.csv` (every attempt). Each run's summary is also on the repo's Actions tab. GitHub emails Ben when a run fails.
- **Settings:** `poster/config.json`. `environment` is `sandbox` while the app has Trial access and `production` after Standard access; `live: false` means the hourly run only keeps the sign-in fresh. Pins per day are set by the Saturday weekly task, not here.
- **Secrets** (repo Settings > Secrets and variables > Actions): `PINTEREST_APP_ID`, `PINTEREST_APP_SECRET`, `PINTEREST_REFRESH_TOKEN`.
- **Sign-in:** run `python connect_pinterest.py` on the PC once (add `--production` after Standard access) and save the key it writes as `PINTEREST_REFRESH_TOKEN`. Pinterest renews the key every time it's used; the job keeps the latest one, encrypted, in `state/token.enc`. If the sign-in ever stops working, run the script again and update the secret.
- **Manual runs:** Actions tab > "Post pins to Pinterest" > Run workflow: `dry-run` lists what's due, `test` posts the next two pins now (sandbox only), `run` posts what's due.
