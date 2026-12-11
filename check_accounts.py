"""Read-only provider checks. Never print account data or raw provider errors."""
from social import G, env, is_public, req, tiktok_account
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


if __name__ == "__main__":
    failed = False
    for name, test in [("YouTube", youtube), ("TikTok", tiktok), ("Facebook and Instagram", meta)]:
        try:
            success = test()
        except Exception:
            success = False
        print(name, "OK" if success else "NOT VERIFIED")
        failed |= not success
    raise SystemExit(int(failed))
