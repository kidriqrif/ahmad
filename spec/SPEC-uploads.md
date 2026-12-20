# SPEC: Video uploads to the owner's short-video accounts

Status: YouTube only, being built (section 7). Instagram and TikTok are scope only.

## 1. What was asked

The owner wants Ahmad to help upload videos to the owner's own short-video accounts.
This spec checks the official APIs for YouTube, Instagram and TikTok.
It states what the owner must set up, what is free, what is restricted, and how Ahmad would work with them.
Nothing here is coded. No account was tried.

## 2. Rules (set by the owner)

- Every outside service must be free.
- Anything public needs the owner's explicit yes. Changed 2026-12-20: for the video factory in section 7 the
  owner gave one standing yes ("public B", "fully automatic, nothing on my end"), so those posts need no
  per-post approval. Everything else public still needs a yes for each post.
- Ahmad never creates accounts.
- Ahmad never types the owner's passwords.
- Ahmad never tries to evade a platform's detection.
- A new dependency or a new action kind needs the owner's yes first. Given 2026-12-20 for the video factory
  ("add whatever you need"): `imageio-ffmpeg` (a bundled ffmpeg), added to the `voice` extra only.

## 3. Per-platform facts

Source key: "verified" means the official page said it. "unverified" means it did not, or the page was empty.

### YouTube (Data API v3, videos.insert)

- Sign-in: OAuth 2.0. Scopes include `https://www.googleapis.com/auth/youtube.upload`. Source: https://developers.google.com/youtube/v3/docs/videos/insert (verified)
- Owner creates: a Google Cloud project, the YouTube Data API enabled, and an OAuth client. Source: https://developers.google.com/youtube/v3/guides/auth/server-side-web-apps (verified, general Google steps)
- Free quota: 10,000 units per day for most endpoints. `videos.insert` costs 1 unit per call, with a default of 100 uploads per day per project. Source: https://developers.google.com/youtube/v3/determine_quota_cost (verified)
- Unaudited projects: the official page says videos from unverified API projects "aren't restricted to private viewing mode". It also says no audit is needed to upload `public` or `unlisted` within the default quota. Source: https://developers.google.com/youtube/v3/guides/quota_and_compliance_audits (verified on the live page, 2026-12-20)
- The default quota is separate for uploads: 100 `videos.insert` calls per day, at a cost of 1 per call. Source: https://developers.google.com/youtube/v3/determine_quota_cost (verified on the live page, 2026-12-20)
- Some third-party posts claim a private lock on unaudited uploads. The official page says otherwise, so this spec follows the official page.
- Sign-in expiry: a Google Cloud project whose consent screen is "External" with publishing status "Testing" is issued refresh tokens that expire after 7 days (unless the scopes are only name, email and profile). An upload job on that setup would need the owner to sign in again every week; moving the app to "In production" avoids it. Source: https://developers.google.com/identity/protocols/oauth2 (verified on the live page, 2026-12-20)
- Sign-in method: Google's "limited-input device" flow, which needs no local web address, allows only the broad `youtube` and `youtube.readonly` scopes, not `youtube.upload`. Source: https://developers.google.com/identity/protocols/oauth2/limited-input-device (verified on the live page, 2026-12-20). So the narrow upload scope needs the installed-app flow, where a one-time sign-in on the owner's own terminal opens a browser and listens briefly on a loopback address (127.0.0.1). That login would be a separate command the owner runs; Ahmad's core and hands would never open a listener.
- Public apps that use user-data scopes must pass a verification process. Source: https://developers.google.com/youtube/v3/guides/auth/server-side-web-apps (verified)
- Private value name for `privacyStatus`: unverified (the insert page only named `public` as default). `unlisted` is confirmed by the audit page above.
- Scheduling with `publishAt`: unverified (not on the insert page).

### Instagram (Graph API content publishing)

- Sign-in: OAuth through Facebook Login, Instagram Login or Unified Login. Needs `instagram_content_publish` or `instagram_business_content_publish`. Source: https://developers.facebook.com/docs/instagram-platform/content-publishing (verified)
- Owner creates: a professional account (the page covers professional accounts only; business and creator types: unverified). A Facebook developer app: unverified (steps not fetched). A linked Page that has finished Page Publishing Authorization, if the page requires it. Source: same page (verified for the PPA rule)
- Flow: POST `/<IG_ID>/media` with `video_url` and `media_type=REELS`, then POST `/<IG_ID>/media_publish`. Source: same page (verified)
- The `video_url` must be a publicly hosted file. Resumable upload is also offered. Free public hosting for the owner's files is unverified.
- Limit: 100 API-published posts per 24-hour moving period. Source: same page (verified)
- Unpublished containers expire after 24 hours. Source: same page (verified)
- Free cost per call: unverified (no fee figure on the page). Token lifetime: unverified. Forced-private rule for unreviewed apps: unverified (page says apps need Advanced or Standard Access).
- Scheduling: the page does not document it. Unverified.

### TikTok (Content Posting API, Direct Post)

- Sign-in: OAuth. The publish endpoint needs the `video.publish` scope. Source: https://developers.tiktok.com/doc/content-posting-api-reference-direct-post (verified). `video.upload` scope: unverified.
- Owner creates: a TikTok developer app and an audit request. The get-started page returned no text, so the steps are unverified. Source: https://developers.tiktok.com/doc/content-posting-api-get-started (page empty)
- Free quota: no fee stated. 6 requests per minute per user token. Upload URL is valid for 1 hour. Source: direct-post page (verified)
- Daily caps: a posting cap of "typically around 15 posts per day" per creator account, shared by Direct Post clients. Source: https://developers.tiktok.com/docs/en/content-sharing-guidelines (verified, "typically" wording). Exact numeric cap for the API: unverified.
- Unaudited clients: content is `SELF_ONLY` (only the creator sees it). Maximum 5 users per 24 hours. Every account must be private at posting time. To go public, the owner switches the account to public and sets each post to "Everyone". Source: https://developers.tiktok.com/docs/en/content-sharing-guidelines (verified)
- A passing audit lifts the restriction. Source: same page (verified)
- Token expiry: unverified (the page only says to refresh on 401).
- Scheduling: not in the fetched pages. Unverified.

## 4. How it would work with Ahmad

Superseded by section 7 for YouTube (the owner chose that Ahmad makes the videos and posts them public by
itself). The text below stays for Instagram and TikTok.

1. The owner puts the video files in a folder that the owner picks. Ahmad does not generate or copy other people's videos.
2. Ahmad uploads each file through the official API as private, unlisted, or scheduled (only where the platform allows scheduling; see section 3).
3. Ahmad then asks the owner at the laptop, using the owner's voice key. Ahmad makes the post public only after a clear yes from the owner.
4. Sign-in tokens live in `ahmad.env`, like the other keys. Ahmad never sees or types passwords.
5. A plain `httpx` call to each API needs no new dependency. A Google client library would be a new dependency and needs the owner's yes first.
6. "Publish to a public account" would be a new action kind at level 3. It needs the owner's yes before it is added.

## 5. Risks

- Platform rules on automated or repetitive posting, especially across several accounts.
- Reused content and copyright. Ahmad uses only the owner's own files.
- Account limits or bans if the posting volume is high.
- The unaudited restrictions above (TikTok private-only, 5 users per day).
- Ahmad will not hide that the posts are automated.

## 6. Questions for the owner, and first step

Questions the owner must answer:

1. Which platform first?
2. Who owns the cloud project and the developer apps? (The owner, by the rules.)
3. Where do the videos come from? (A folder on the laptop the owner chooses?)

Decision 2026-12-20 (the owner said to choose the recommended path while away): nothing is coded yet. The code needs the owner's Google Cloud OAuth client and a live sign-in to be tested at all, and a first upload cannot be checked against a fake alone, so the build waits until the owner can do those two steps with Ahmad watching the result.

Recommended first step: YouTube only. Upload as private with `videos.insert`. The owner publishes by hand in YouTube Studio. No public action is added.

Not tried against any real account.

## 7. The video factory (YouTube, decided 2026-12-20)

Owner decisions: "public B" (Ahmad writes and makes the videos itself, then posts them public with no
per-post approval), "fully automatic, nothing on my end", "use the NVIDIA key for images", "add whatever you
need", "voice stays as it is currently" (Ahmad's own Kokoro voice, `am_michael`, from `voice.env`).
The channel promotes the owner's web app on a separate support Google account.

### Who does what (two accounts, so the work is split by file drop, no new pipe, no new listener)

- **Core (account `ahmad`, holds the NVIDIA key and the YouTube sign-in).** Plans the video, writes the script
  and the pictures into a job folder, later uploads the finished file, texts the owner the link. No new
  dependency: `httpx` only.
- **Voice side (the owner's account, has Kokoro).** Turns a job folder into `video.mp4`: reads the script
  aloud with Kokoro, burns captions in, joins it with ffmpeg (the new `imageio-ffmpeg`). Started by the voice
  daemon, in its own low-priority process, so the daemon never stalls.
- **The shared folder** `C:\Users\Public\Videos\Ahmad` (both accounts may write there):
  `brief.md` (written by the owner), `jobs/<id>/job.json`, `jobs/<id>/scene<N>.png`,
  `jobs/<id>/video.mp4` (written as `video.part`, then renamed), `jobs/<id>/failed.txt` (error class only).

### The brief (what stops Ahmad inventing claims)

The flow does nothing until `brief.md` exists. Headings: `# Name`, `## URL`, `## What it is`,
`## Allowed claims`, `## Never say`, `## Angles` (a list; each video takes the next one in turn),
`## Style` (optional, pictures). The script may use only the allowed claims. A video whose script contains a
"never say" phrase, a claim-sounding number the brief does not hold, or markup is thrown away and redone.

### Rules the code keeps

- At most 3 uploads a day (a hard cap), and about one new video per 8 hours. Never the same file twice (the
  hash of every upload is kept). Nothing is made while Ahmad is halted ("stop" halts it).
- `status.containsSyntheticMedia=true`, `selfDeclaredMadeForKids=false`, and the description says the video is
  made with AI. Pictures never ask for text, logos or real people.
- Privacy comes from `YOUTUBE_PRIVACY` (default `private`). The first live uploads stay private while the owner
  watches them; the owner then sets `YOUTUBE_PRIVACY=public` once. Only `private`, `unlisted` and `public` are accepted.
- After each upload Ahmad texts the owner the link. A failure is texted once, with the error class only.
- Sign-in: `python -m ahmad.core.youtube login` (the owner's terminal, scope `youtube.upload` only, like the
  calendar login). Settings `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`.
- The upload folder is the only place a video is read from, and only the file a job of Ahmad's own made.
- Nothing is logged except job ids, states, timings and error classes.

### States (table `videos`)

`drafted` (script and pictures written) -> `rendered` (video.mp4 found and checked) -> `uploaded`, or
`failed` (render timed out after 60 minutes, `failed.txt`, or 3 upload failures).

### Not verified against live services

NVIDIA image endpoints (request shape of FLUX.2 klein is a documented guess; the first live run goes through core),
YouTube upload against a real channel, the first public video. First live upload: private.
