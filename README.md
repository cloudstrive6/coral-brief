# Scheduled cross-poster

A PC publisher puts each short on a draft release of this repo (`video.mp4`, then `post.json` with the slot time and caption). `.github/workflows/social.yml` posts every short whose slot has passed to Instagram and TikTok.

- Post state is kept in `state.json` (idempotent).
- All keys live in this repo's GitHub secrets; nothing secret is in the code.
- Started by an outside cron trigger; the in-repo schedule is a fallback.
- To test without posting, run the workflow by hand with dry run on.
