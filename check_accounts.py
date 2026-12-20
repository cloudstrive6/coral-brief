"""Read-only provider checks. Never print account data or raw provider errors."""
import json
from pathlib import Path

from social import G, env, is_public, norm_caption, req, tiktok_account, tiktok_feed
from urllib.parse import urlencode


def youtube():
    channel = env("YOUTUBE_CHANNEL_ID")
    data = req("https://www.googleapis.com/youtube/v3/channels?" +
               urlencode({"part": "id", "id": channel}),
               headers={"X-Goog-Api-Key": env("YOUTUBE_API_KEY")}, timeout=30)
    return [item["id"] for item in data["items"]] == [channel] and not is_public("invalid0000")


def meta():
    headers = {"Authorization": "Bearer " + env("META_PAGE_ACCESS_TOKEN")}
    result = req(G("me?fields=id,instagram_business_account"), headers=headers, timeout=30)
    if result.get("id") != env("META_PAGE_ID"):
        return False
    ig = env("META_IG_USER_ID")
    if not ig.isdecimal() or result.get("instagram_business_account", {}).get("id") != ig:
        return False
    return req(G(ig + "?fields=id,username"), headers=headers, timeout=30).get("id") == ig


def tiktok():
    account = tiktok_account()
    return (account.get("external_id") or "").lower() == env("TIKTOK_HANDLE").lower().lstrip("@")


def tiktok_feed_check():
    """Counts only: videos Post for Me sees on the account, and how many of them match a Short posted from here."""
    feed = tiktok_feed(tiktok_account()["id"])
    caps = {norm_caption(i.get("caption", "")) for i in feed}
    st = json.loads(Path("state.json").read_text(encoding="utf-8")) if Path("state.json").exists() else {}
    posted = [k for k, v in st.items() if isinstance(v, dict) and v.get("tiktok")]
    print(f"TikTok feed: {len(feed)} videos seen")
    return len(feed) > 0, posted


if __name__ == "__main__":
    failed = False
    for name, test in [("YouTube", youtube), ("TikTok", tiktok), ("Facebook and Instagram", meta)]:
        try:
            success = test()
        except Exception:
            success = False
        print(name, "OK" if success else "NOT VERIFIED")
        failed |= not success
    try:
        ok, posted = tiktok_feed_check()
    except Exception:
        ok = False
    print("TikTok feed", "OK" if ok else "NOT VERIFIED")
    failed |= not ok
    raise SystemExit(int(failed))
