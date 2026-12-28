"""Cloud cross-poster, run by .github/workflows/social.yml.

The PC publisher schedules each short on YouTube and as a Facebook Reel, then puts the video and a post.json
(slot time, caption) on a draft release `bt-<id>` in this repo. This script posts every short whose YouTube slot
has passed:
  - Instagram Reel through the channel Meta app (video_url: a GitHub signed link that expires within the hour)
  - TikTok through Post for Me, labelled AI-generated
It also puts one Follow comment on each new Facebook Reel (fb_comments; off unless FB_COMMENT=on).
state.json records every finished step, so a rerun only does what is left.

Env (GitHub secrets): META_PAGE_ACCESS_TOKEN, META_IG_USER_ID, POSTFORME_API_KEY, TIKTOK_HANDLE,
TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, GH_TOKEN (workflow token). Optional: DRY_RUN=1, TIKTOK_PRIVACY.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
STATE = HERE / "state.json"
REPO = os.environ.get("GITHUB_REPOSITORY", "cloudstrive6/coral-brief")
GV = "v23.0"
PFM = "https://api.postforme.dev/v1"
TIKTOK_HANDLE = os.environ.get("TIKTOK_HANDLE", "").strip().lstrip("@").lower()
MAX_TRIES = 8
PLAIN_RETRIES = 3   # TikTok "plain" failure (anything but the daily cap): retry once an hour, 3 times, then tell the owner
PLAIN_GAP = dt.timedelta(hours=1)


class PlainFail(RuntimeError):
    """Post for Me answered a TikTok post with a failure that is not the daily cap."""
PER_RUN = 2
FB_PAGE_LINK = "facebook.com/BeeTeeStudio"
DRY = os.environ.get("DRY_RUN") == "1"


def env(k: str) -> str:
    v = os.environ.get(k, "").strip()
    if not v:
        raise RuntimeError(f"missing secret {k}")
    return v


def req(url, data=None, method=None, headers=None, timeout=300):
    body = urllib.parse.urlencode(data).encode() if isinstance(data, dict) else data
    r = urllib.request.Request(url, data=body, method=method or ("POST" if body is not None else "GET"),
                               headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as resp:
            return json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        body = re.sub(r"https://[^\s'\"]*githubusercontent[^\s'\"]*", "<signed link>", repr(e.read()[:500]))
        raise RuntimeError(f"HTTP {e.code} from {url.split('?')[0]}: {body}") from None


def telegram(text: str) -> None:
    tok, chat = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    print(text, flush=True)
    if tok and chat and not DRY:
        try:
            req(f"https://api.telegram.org/bot{tok}/sendMessage", {"chat_id": chat, "text": text[:4000]})
        except Exception as e:
            print("telegram failed:", type(e).__name__)


def gh(*args) -> str:
    return subprocess.run(["gh", *args], check=True, capture_output=True, text=True).stdout


def G(path: str) -> str:
    return f"https://graph.facebook.com/{GV}/{path}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def signed_asset_url(asset_id: int) -> str:
    """Short-lived signed download link for a draft-release asset (GitHub signs it for about an hour). Never log it."""
    r = urllib.request.Request(f"https://api.github.com/repos/{REPO}/releases/assets/{asset_id}",
                               headers={"Authorization": f"Bearer {env('GH_TOKEN')}", "Accept": "application/octet-stream",
                                        "X-GitHub-Api-Version": "2022-11-28"})
    try:
        urllib.request.build_opener(_NoRedirect).open(r, timeout=60)
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location") if e.code in (301, 302, 303, 307) else None
        if loc and loc.startswith("https://"):
            return loc
        raise RuntimeError(f"GitHub asset {asset_id}: HTTP {e.code}, no signed link") from None
    raise RuntimeError(f"GitHub asset {asset_id}: no redirect to a signed link")


def instagram_reel(asset_id: int, caption: str, st: dict, cover_id: int | None = None) -> dict:
    """Instagram Reel from a video_url container.

    Since 2026-12-18 Meta's resumable rupload (raw bytes or file_url header) answers HTTP 400 ProcessingFailedError for
    every file, stores 0 bytes (video_status: FILE_NOT_FOUND) and still flips the container to FINISHED; publishing such
    a container gives an empty post that vanishes (pilot03, 2026-12-20). So Meta fetches the video itself from a GitHub
    signed link that expires within the hour, and a resumable container is published only if Meta holds its bytes.

    cover_id: the release's cover.jpg, sent as cover_url (a cover cannot be changed after posting). It is an extra: if
    Meta refuses a container with the cover, the Reel goes out without it (st["ig_nocover"])."""
    tok, ig = env("META_PAGE_ACCESS_TOKEN"), env("META_IG_USER_ID")
    status = lambda cid, f="status_code,status": req(G(f"{cid}?fields={f}&access_token={tok}"))
    cid = st.get("ig_cid")
    if cid and st.get("ig_kind") != "video_url":
        # Container from the old resumable path: keep it only if Meta really has the bytes.
        try:
            up = (status(cid, "status_code,video_status").get("video_status") or {}).get("uploading_phase") or {}
        except RuntimeError:
            up = {}
        if not (up.get("status") == "complete" or int(up.get("bytes_transferred") or 0) > 0):
            print(f"instagram: old container {cid} holds no video bytes; making a new one", flush=True)
            cid = None
    if cid:
        j = status(cid)
        if j.get("status_code") == "PUBLISHED":
            return {"id": None, "url": None, "container": cid}
        if j.get("status_code") in ("ERROR", "EXPIRED"):
            cid = None
            if st.pop("ig_cover", None):
                st["ig_nocover"] = True
    if not cid:
        for k in ("ig_cid", "ig_kind", "ig_upload_err", "ig_cover"):
            st.pop(k, None)
        make = lambda **extra: req(G(f"{ig}/media"), {"media_type": "REELS", "video_url": signed_asset_url(asset_id),
                                                      "caption": caption, "share_to_feed": "true", "access_token": tok, **extra})
        c = None
        if cover_id and not st.get("ig_nocover"):
            try:
                c = make(cover_url=signed_asset_url(cover_id))
                st["ig_cover"] = True
            except Exception as e:
                print(f"instagram: container with the cover refused ({type(e).__name__}); posting without it", flush=True)
                st["ig_nocover"] = True
        cid = (c or make())["id"]
        st["ig_cid"], st["ig_kind"] = cid, "video_url"
        save()
    until = time.time() + 15 * 60
    while True:
        j = status(cid)
        if j.get("status_code") == "FINISHED":
            break
        if j.get("status_code") == "PUBLISHED":
            return {"id": None, "url": None, "container": cid}
        if j.get("status_code") in ("ERROR", "EXPIRED"):
            st.pop("ig_cid", None)
            st.pop("ig_kind", None)
            if st.pop("ig_cover", None):
                st["ig_nocover"] = True   # the cover may be the cause: once more now, without it
                print("instagram: container with the cover failed; trying without it", flush=True)
                return instagram_reel(asset_id, caption, st)
            raise RuntimeError(f"Instagram container {cid} {j.get('status_code')}: {j.get('status')}")
        if time.time() > until:
            # The signed link is gone within the hour, so a container that never finished is dropped and made again.
            st.pop("ig_cid", None)
            st.pop("ig_kind", None)
            if st.pop("ig_cover", None):
                st["ig_nocover"] = True
            raise RuntimeError(f"Instagram container {cid} still {j.get('status_code')} after 15 min; a new one next try")
        time.sleep(10)
    try:
        pid = req(G(f"{ig}/media_publish"), {"creation_id": cid, "access_token": tok})["id"]
    except RuntimeError:
        time.sleep(20)
        if status(cid).get("status_code") == "PUBLISHED":
            return {"id": None, "url": None, "container": cid}
        raise
    try:
        link = req(G(f"{pid}?fields=permalink&access_token={tok}")).get("permalink")
    except RuntimeError:
        link = None
    return {"id": pid, "url": link, "container": cid}


def pfm(method: str, path: str, body: dict | None = None):
    return req(f"{PFM}{path}", data=json.dumps(body).encode() if body is not None else None, method=method,
               headers={"Authorization": f"Bearer {env('POSTFORME_API_KEY')}", "Content-Type": "application/json"},
               timeout=120)


def tiktok_account() -> dict:
    if not TIKTOK_HANDLE:
        raise RuntimeError("missing secret TIKTOK_HANDLE")
    accts = pfm("GET", "/social-accounts?platform=tiktok&limit=50").get("data", [])
    a = next((x for x in accts if (x.get("username") or "").lstrip("@").lower() == TIKTOK_HANDLE
              or (x.get("external_id") or "").lower() == TIKTOK_HANDLE), None)
    if not a:
        raise RuntimeError(f"Post for Me: no TikTok @{TIKTOK_HANDLE} in this project "
                           f"(found: {', '.join(x.get('username') or '?' for x in accts) or 'none'})")
    if a.get("status") != "connected":
        raise RuntimeError(f"Post for Me: @{TIKTOK_HANDLE} is {a.get('status')}; reconnect it at app.postforme.dev")
    return a


def norm_caption(text: str) -> str:
    """Caption without hashtags, case or spacing, first 60 characters: enough to tell our Shorts apart."""
    text = re.sub(r"#\S+", " ", text or "")
    return re.sub(r"\s+", " ", text).strip().lower()[:60]


def tiktok_feed(acct_id: str, limit: int = 50) -> list[dict]:
    """Videos on the TikTok account as Post for Me sees them (read only; not counted as a post on the plan)."""
    return pfm("GET", f"/social-account-feeds/{acct_id}?limit={limit}").get("data") or []


def tiktok_already_there(acct_id: str, caption: str, since: str) -> dict | None:
    """A video with this caption posted at or after the slot (10 min early allowed), or None."""
    want, t0 = norm_caption(caption), dt.datetime.fromisoformat(since) - dt.timedelta(minutes=10)
    for item in tiktok_feed(acct_id):
        if norm_caption(item.get("caption", "")) != want:
            continue
        at = item.get("posted_at")
        if at and dt.datetime.fromisoformat(at.replace("Z", "+00:00")) < t0:
            continue
        return item
    return None


def tiktok_post(video: Path, caption: str, st: dict, since: str | None = None) -> dict:
    if st.get("tt_pending") and not st.get("tt_post"):
        raise RuntimeError("Check the provider for a prior submission before retrying.")
    acct = tiktok_account()
    if st.get("tt_plain") and not st.get("tt_post") and since:
        # A plain failure has twice put the video on TikTok all the same. Look before posting again (owner, 2026-12-21).
        hit = tiktok_already_there(acct["id"], caption, since)
        if hit:
            return {"id": hit.get("platform_post_id") or hit.get("external_post_id"), "url": hit.get("platform_url"),
                    "found_after_error": True}
    if not st.get("tt_post"):
        u = pfm("POST", "/media/create-upload-url", {})
        r = urllib.request.Request(u["upload_url"], data=video.read_bytes(), method="PUT",
                                   headers={"Content-Type": "video/mp4"})
        with urllib.request.urlopen(r, timeout=1800):
            pass
        # Persist before the irreversible request. Reconcile a lost response manually.
        st["tt_pending"] = True
        save()
        p = pfm("POST", "/social-posts", {
            "caption": caption[:2200], "social_accounts": [acct["id"]],
            "media": [{"url": u["media_url"], "thumbnail_timestamp_ms": 1000}],
            "platform_configurations": {"tiktok": {
                "privacy_status": os.environ.get("TIKTOK_PRIVACY", "public"),
                "allow_comment": True, "allow_duet": True, "allow_stitch": True,
                "is_ai_generated": True}}})
        st["tt_post"] = p["id"]
        st.pop("tt_pending", None)
        save()
    for _ in range(40):
        res = (pfm("GET", f"/social-post-results?post_id={st['tt_post']}").get("data") or [None])[0]
        if res:
            if not res.get("success"):
                err = json.dumps(res.get("error"))[:400]
                st.pop("tt_post", None)
                save()
                cls = RuntimeError if "daily cap" in err.lower() else PlainFail
                raise cls(f"TikTok via Post for Me failed: {err}")
            pd = res.get("platform_data") or {}
            return {"id": pd.get("id") or st["tt_post"], "url": pd.get("url")}
        time.sleep(15)
    raise RuntimeError("TikTok result not back after 10 min; the next run checks again")


S: dict = {}


def save() -> None:
    if DRY:
        return
    STATE.write_text(json.dumps(S, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    if os.environ.get("GITHUB_ACTIONS") != "true" or DRY:
        return
    git = lambda *a: subprocess.run(["git", *a], cwd=HERE, capture_output=True, text=True)
    git("add", "state.json").check_returncode()
    if git("diff", "--cached", "--quiet").returncode == 0:
        return
    git("-c", "user.name=poster-bot", "-c", f"user.email={os.environ.get('GITHUB_REPOSITORY_OWNER_ID', '0')}"
        f"+{os.environ.get('GITHUB_REPOSITORY_OWNER', 'bot')}@users.noreply.github.com", "commit", "-q", "-m", "social: post state").check_returncode()
    for _ in range(3):
        if git("pull", "--rebase", "-q").returncode == 0 and git("push", "-q").returncode == 0:
            return
        time.sleep(5)
    raise SystemExit("State push failed. Stop posting and retry the push in the final step.")


def due_posts() -> list[dict]:
    rels = json.loads(gh("api", f"repos/{REPO}/releases?per_page=100"))
    out = []
    for r in rels:
        tag = r["tag_name"]
        if r.get("draft") is not True or not tag.startswith("bt-") or "post.json" not in {a["name"] for a in r.get("assets", [])}:
            continue
        try:
            with tempfile.TemporaryDirectory() as t:
                gh("release", "download", tag, "--repo", REPO, "--pattern", "post.json", "--dir", t)
                assets = {a["name"]: a["id"] for a in r.get("assets", [])}
                out.append(json.loads((Path(t) / "post.json").read_text(encoding="utf-8"))
                           | {"tag": tag, "video_asset": assets.get("video.mp4"), "cover_asset": assets.get("cover.jpg")})
        except Exception as e:
            print(f"{tag}: cannot read post.json, skipped this run: {type(e).__name__}", flush=True)
    return sorted(out, key=lambda p: p["at"])


def backoff_ok(st: dict, k: str, now: dt.datetime) -> bool:
    n = st.get(k + "_tries", 0)
    if n >= MAX_TRIES:
        return False
    nxt = st.get(k + "_next")
    # 5 minutes' grace: a run starts a few seconds before the time the previous run set, which used to skip a slot
    return not nxt or dt.datetime.fromisoformat(nxt) <= now + dt.timedelta(minutes=5)


def is_public(video_id: str) -> bool:
    if not video_id:
        return False
    query = urllib.parse.urlencode({"part": "status", "id": video_id})
    result = req("https://www.googleapis.com/youtube/v3/videos?" + query,
                 headers={"X-Goog-Api-Key": env("YOUTUBE_API_KEY")}, timeout=30)
    return any(v.get("id") == video_id and v.get("status", {}).get("privacyStatus") == "public"
               for v in result.get("items", []))


def fb_comments(now: dt.datetime) -> int:
    """One Follow comment, as the Page, on each Reel that went public after this was switched on. Returns failures.

    Wordings: fb_comments.json, used in turn. Off switch: repo variable FB_COMMENT (anything but "on" is off).
    Never twice on one Reel: comments already there are read first, "pending" is saved and pushed before the request,
    and when the answer to that request is lost it is never sent again, only looked for."""
    on = os.environ.get("FB_COMMENT", "").strip().lower() == "on"
    if not on:
        if (S.get("_fb_comments") or {}).pop("since", None):
            save()   # switched off: Reels that go public meanwhile stay without a comment
        print("facebook comments: off", flush=True)
        return 0
    texts = json.loads((HERE / "fb_comments.json").read_text(encoding="utf-8"))
    book = S.setdefault("_fb_comments", {})
    if not book.get("since"):
        book["since"] = now.isoformat(timespec="seconds")   # Reels already public are left alone
        save()
    oldest = max(dt.datetime.fromisoformat(book["since"]), now - dt.timedelta(hours=24))
    auth = {"Authorization": f"Bearer {env('META_PAGE_ACCESS_TOKEN')}"}
    get = lambda path, **q: req(G(path) + "?" + urllib.parse.urlencode(q), headers=auth, timeout=60)
    page = get("me", fields="id")["id"]
    posts = get("me/published_posts", fields="id,created_time,permalink_url", limit=25).get("data") or []
    failed = 0
    for post in sorted(posts, key=lambda x: x["created_time"]):
        pid, link = post["id"], post.get("permalink_url") or ""
        if "/reel/" not in link or dt.datetime.fromisoformat(post["created_time"]) <= oldest:
            continue
        st = book.get(pid) or {}
        if st.get("done") or st.get("stopped"):
            continue
        if DRY:
            print(f"facebook comment due: {link}", flush=True)
            continue
        book[pid] = st
        sent = False
        try:
            there = get(f"{pid}/comments", fields="id,from,message", filter="stream", limit=100).get("data") or []
            # Our comment, not a reply the owner typed: it carries the Page link (or is one of the wordings)
            mine = next((c for c in there if (c.get("message") or "").strip() in texts
                         or ((c.get("from") or {}).get("id") == page and FB_PAGE_LINK in (c.get("message") or ""))), None)
            if mine:
                st.update(done=mine["id"], found=True)
                st.pop("pending", None)
                save()
                continue
            if st.get("pending"):
                st["looked"] = st.get("looked", 0) + 1
                if st["looked"] >= 2:
                    st["stopped"] = True
                    telegram(f"coral-brief: Facebook never confirmed the Follow comment on {link} and it does not show. "
                             f"It is not sent again, to avoid two. Add it by hand if it is missing.")
                save()
                continue
            text = texts[book.get("n", 0) % len(texts)]
            st["pending"] = now.isoformat(timespec="seconds")
            save()
            sent = True
            st["done"] = req(G(f"{pid}/comments"), {"message": text}, headers=auth, timeout=60)["id"]
            st.pop("pending", None)
            book["n"] = book.get("n", 0) + 1
            save()
            telegram(f"coral-brief: Follow comment is on the new Reel. Pin it here: {link}")
        except Exception as e:
            failed += 1
            why = str(e)
            http, code = re.match(r"HTTP (\d+)", why), re.search(r'"code":\s*(\d+)', why)
            print(f"facebook comment {'post' if sent else 'read'} failed: {type(e).__name__}"
                  f" HTTP {http[1] if http else '-'} code {code[1] if code else '-'}", flush=True)
            # Only a plain no to this run's own request proves nothing was posted. A failed read, a timeout or a
            # transient error proves nothing, so "pending" stays and the comment is never sent again.
            if sent and http and code and http[1] in ("400", "401", "403", "404") and not re.search(r'"is_transient":\s*true', why):
                st.pop("pending", None)
                st["tries"] = st.get("tries", 0) + 1
                if st["tries"] >= 3:
                    st["stopped"] = True
                    telegram(f"coral-brief: Follow comment refused 3 times on {link}, stopped. {type(e).__name__}")
            save()
    return failed


def run() -> int:
    global S
    S = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    now = dt.datetime.now(dt.timezone.utc)
    failed = done = 0
    t0 = time.time()
    for p in due_posts():
        if done >= PER_RUN or time.time() - t0 > 15 * 60:
            print("per-run cap reached; the rest go next run", flush=True)
            break
        st = S.setdefault(p["id"], {})
        try:
            if dt.datetime.fromisoformat(p["at"]) > now:
                print(f"{p['id']}: not live until {p['at']}")
                continue
            jobs = [("instagram", lambda v: instagram_reel(p["video_asset"], p["caption"], st, p.get("cover_asset"))),
                    ("tiktok", lambda v: tiktok_post(v, p["caption"], st, p["at"]))]
            # post.json may carry "only": ["instagram"] or ["tiktok"] when each platform gets its own video
            only = p.get("only") or ["instagram", "tiktok"]
            todo = [(k, f) for k, f in jobs if k in only and not st.get(k) and backoff_ok(st, k, now)]
            if not todo:
                continue
            print(f"{p['id']}: posting {', '.join(k for k, _ in todo)}", flush=True)
            if DRY:
                continue
            if not is_public(p.get("yt")):
                print("Waiting for a public YouTube video", flush=True)
                continue
            done += 1
            with tempfile.TemporaryDirectory() as t:
                gh("release", "download", p["tag"], "--repo", REPO, "--pattern", "video.mp4", "--dir", t)
                video = Path(t) / "video.mp4"
                for k, f in todo:
                    try:
                        st[k] = f(video)
                        st[k]["at"] = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
                        for x in ("_tries", "_next", "_error"):
                            st.pop(k + x, None)
                        if k == "tiktok":
                            st.pop("tt_plain", None)
                        extra = (" (it had landed despite Post for Me's error, so no retry was made)"
                                 if st[k].get("found_after_error") else "")
                        telegram(f"coral-brief: {p['id']} on {k}{extra}")
                    except PlainFail as e:
                        # Owner's rule (2026-12-21): 3 more tries, one an hour; a Telegram message only after the third
                        failed += 1
                        n = st["tt_plain"] = st.get("tt_plain", 0) + 1
                        st[k + "_error"] = "PlainFail"
                        print("detail:", str(e)[:300], flush=True)
                        if n <= PLAIN_RETRIES:
                            st[k + "_next"] = (now + PLAIN_GAP).isoformat(timespec="seconds")
                            print(f"{p['id']}: tiktok plain failure {n}, retry {n} of {PLAIN_RETRIES} at {st[k + '_next']} UTC",
                                  flush=True)
                        else:
                            st[k + "_tries"] = MAX_TRIES   # stop: no more automatic tries
                            telegram(f"coral-brief: TikTok of {p['id']} failed. Tried {PLAIN_RETRIES} more times, once an "
                                     f"hour, and all failed, so it has stopped. Check TikTok before posting it by hand: "
                                     f"a failed try has left a copy there before.")
                    except Exception as e:
                        failed += 1
                        n = st[k + "_tries"] = st.get(k + "_tries", 0) + 1
                        st[k + "_next"] = (now + dt.timedelta(minutes=min(720, 30 * 2 ** (n - 1)))).isoformat(timespec="seconds")
                        st[k + "_error"] = type(e).__name__
                        more = f"next try {st[k + '_next']} UTC" if n < MAX_TRIES else "no more automatic tries"
                        telegram(f"coral-brief: {k} of {p['id']} FAILED (try {n}, {more}).\n{type(e).__name__}"[:900])
                        # Log only: secret values are masked by Actions; account lists are cut.
                        print("detail:", re.sub(r"\(found:.*?\)", "(found: cut)", str(e))[:300], flush=True)
                    save()
        except Exception as e:
            failed += 1
            telegram(f"coral-brief: could not handle {p['id']}: {type(e).__name__}"[:900])
    try:
        failed += fb_comments(now)
    except Exception as e:   # an extra: it never stops the posts, which are done by now
        failed += 1
        http = re.match(r"HTTP (\d+)", str(e))
        print(f"facebook comments: {type(e).__name__} HTTP {http[1] if http else '-'}", flush=True)
    save()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(run())
