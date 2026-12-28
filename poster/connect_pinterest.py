#!/usr/bin/env python3
"""Connect the B Cubed Designs Pin Scheduler to your Pinterest account (run once on your PC).

    python connect_pinterest.py              # Trial access: Pinterest's sandbox
    python connect_pinterest.py --demo       # ...and post one test pin (for the Standard-access demo video)
    python connect_pinterest.py --production # after Standard access is approved

What it does:
 1. Opens Pinterest's "Allow access?" page in your browser.
 2. After you click Allow, bcubed-designs.com/oauth.html shows a code: paste it here.
 3. Swaps the code for a sign-in key (refresh token) and saves it to
    pinterest_refresh_token.txt next to this script. It is NOT shown on screen, so
    it is safe to screen-record this for the demo video.
 4. Copy that file's contents into the Pins repo on GitHub as the secret
    PINTEREST_REFRESH_TOKEN (Settings > Secrets and variables > Actions), then
    delete the file.
Only Python's standard library is used: nothing to install.
"""
import argparse, base64, getpass, json, os, secrets, sys, urllib.error, urllib.parse, urllib.request, webbrowser

APP_ID = "1657975"
REDIRECT = "https://bcubed-designs.com/oauth.html"
SCOPES = "boards:read,boards:write,pins:read,pins:write,user_accounts:read"
BASES = {"sandbox": "https://api-sandbox.pinterest.com/v5", "production": "https://api.pinterest.com/v5"}
DEMO_IMAGE = "https://bcubeddesigns.github.io/Pins/week5/2027-01-04_0701_sloth-and-friends-having-tea_scandi.jpg"
DEMO_LINK = "https://displate.com/displate/11701205?art=6151a5bc4474c"


def call(method, url, token=None, basic=None, form=None, body=None):
    headers = {}
    data = None
    if token:
        headers["Authorization"] = "Bearer " + token
    if basic:
        headers["Authorization"] = "Basic " + base64.b64encode(f"{basic[0]}:{basic[1]}".encode()).decode()
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read()
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            j = json.loads(e.read())
            msg = j.get("message") or j.get("error_description") or j.get("error") or str(j)
        except ValueError:
            msg = e.reason
        sys.exit(f"\nPinterest said: HTTP {e.code}: {msg}")


def main():
    ap = argparse.ArgumentParser(description="Connect the Pin Scheduler to Pinterest")
    ap.add_argument("--production", action="store_true", help="use the live API (after Standard access)")
    ap.add_argument("--demo", action="store_true", help="also post one test pin")
    a = ap.parse_args()
    env = "production" if a.production else "sandbox"
    base = BASES[env]

    print(f"\nB Cubed Designs Pin Scheduler: connect to Pinterest ({env})\n")
    app_id = input(f"App ID [{APP_ID}]: ").strip() or APP_ID
    app_secret = getpass.getpass("App secret (from developers.pinterest.com > My apps > Manage; hidden as you type): ").strip()
    if not app_secret:
        sys.exit("No app secret entered.")
    print(f"(Secret entered: {len(app_secret)} characters. Pinterest app secrets are usually 40 letters and numbers.)")
    if "•" in app_secret or "*" in app_secret:
        sys.exit("That looks like the hidden dots, not the secret: click to show the secret on the Manage page, then copy it.")

    state = secrets.token_urlsafe(6)
    url = "https://www.pinterest.com/oauth/?" + urllib.parse.urlencode({
        "client_id": app_id, "redirect_uri": REDIRECT, "response_type": "code", "scope": SCOPES, "state": state})
    print("\nOpening Pinterest in your browser. Sign in as BCubed Designs if asked, then click Allow.")
    print("If the browser doesn't open, paste this address into it:\n  " + url + "\n")
    webbrowser.open(url)
    code = input("Paste the code shown on the bcubed-designs.com page: ").strip()
    if not code:
        sys.exit("No code entered.")
    print(f"(The page's 'Check' value should be: {state})")

    try:
        tok = call("POST", base + "/oauth/token", basic=(app_id, app_secret),
                   form={"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT})
    except SystemExit as e:
        if "HTTP 401" in str(e):
            sys.exit(str(e) + "\nPinterest didn't accept the App ID and secret. Check the secret on the Manage page"
                     " (reveal it first, then copy it all) and run the script again: each code works only once.")
        raise
    access, refresh = tok.get("access_token"), tok.get("refresh_token")
    if not access or not refresh:
        sys.exit("Pinterest didn't return a sign-in key. Try again from the start (codes work only once).")
    days = int(tok.get("refresh_token_expires_in", 0)) // 86400

    me = call("GET", base + "/user_account", token=access)
    print(f"\nConnected to Pinterest account: {me.get('username', '?')} ({env}).")
    print(f"Granted permissions: {tok.get('scope', SCOPES)}")

    out = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pinterest_refresh_token.txt")
    with open(out, "w", encoding="utf-8") as f:
        f.write(refresh)
    print(f"\nSaved the sign-in key to:\n  {out}")
    print(f"It stays valid for {days or 60} days and the hourly job keeps renewing it.")
    print("Next: on GitHub, open BCubedDesigns/Pins > Settings > Secrets and variables > Actions,")
    print("create (or update) the secret PINTEREST_REFRESH_TOKEN with that file's contents, then delete the file.")

    if a.demo:
        print("\nDemo: creating a test pin...")
        boards = call("GET", base + "/boards?page_size=25", token=access).get("items", [])
        board = next((b for b in boards if b.get("name") == "B Cubed Designs API test"), None) or (boards[0] if boards else None)
        if board is None:
            board = call("POST", base + "/boards", token=access, body={"name": "B Cubed Designs API test", "privacy": "PUBLIC"})
            print(f"Created board: {board['name']}")
        pin = call("POST", base + "/pins", token=access, body={
            "board_id": board["id"],
            "title": "Sloth and Friends Having Tea Wall Art Poster",
            "description": "Test pin from the B Cubed Designs Pin Scheduler: an original illustrated metal poster on Displate.",
            "alt_text": "Illustrated poster of a sloth and friends having tea, shown in a living room",
            "link": DEMO_LINK,
            "media_source": {"source_type": "image_url", "url": DEMO_IMAGE}})
        print(f"Created pin {pin.get('id')} on board '{board['name']}'.")
        print(f"View it at: https://www.pinterest.com/pin/{pin.get('id')}/")
        if env == "sandbox":
            print("(Sandbox pins are only visible to you, on your own profile.)")
    print("\nDone.")


if __name__ == "__main__":
    main()
