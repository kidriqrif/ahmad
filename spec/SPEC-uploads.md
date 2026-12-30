# SPEC: Video uploads to the owner's short-video accounts

Status: YouTube factory built on agent-staging, pending merge and first private upload; crossposting built (section 8), not tried live.

## 1. What was asked

The owner wants Ahmad to help upload videos to the owner's own short-video accounts.
This spec checks the official APIs for YouTube, Instagram and TikTok.
It states what the owner must set up, what is free, what is restricted, and how Ahmad would work with them.
Sections 1 to 6 are the research from before it was built; section 7 describes the code.

## 2. Rules (set by the owner)

- Every outside service must be free.
- Anything public needs the owner's explicit yes. Changed 2026-12-20: for the video factory in section 7 the
  owner gave one standing yes ("public B", "fully automatic, nothing on my end"), so those posts need no
  per-post approval. Everything else public still needs a yes for each post.
- Ahmad never creates accounts.
- Ahmad never types the owner's passwords.
- Ahmad never tries to evade a platform's detection.
- A new dependency or a new action kind needs the owner's yes first. Given 2026-12-20 for the video factory
  ("add whatever you need"): `imageio-ffmpeg` (a bundled ffmpeg), added to the new `video` extra (section 7), which core syncs.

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

Adopted design (2026-12-21): core renders and uploads everything, and nothing runs on the owner's voice side.
An earlier draft split the work between core and the owner's voice side through a shared-folder file drop;
that draft is dropped.

### Who does what (core does all of it)

- **Core (account `ahmad`, holds the NVIDIA key and the YouTube sign-in)** does the whole job: it writes the
  script, makes the clips or pictures, reads the script aloud with Kokoro, burns captions in, joins everything with
  ffmpeg, uploads the finished file to YouTube, and texts the owner the link. Network calls use `httpx` only.
- **New dependencies:** a new `video` extra in `pyproject.toml` holds `kokoro-onnx`, `numpy` and
  `imageio-ffmpeg` (a bundled ffmpeg). `ops/ahmad-release.ps1` syncs that extra for core. The `voice` extra is
  unchanged. This replaces the note in section 2, which said `imageio-ffmpeg` would go into the `voice` extra.
- **The shared folder** `C:\ProgramData\Ahmad\work\video` holds `brief.md` (written by the owner) and a
  `models` folder with the two Kokoro files, `kokoro-v1.0.int8.onnx` and `voices-v1.0.bin`. Core copies those
  two files into its own `~/.ahmad/models` only if the SHA-256 of each matches the pin in `studio.MODEL_FILES`,
  and loads the voice only from its own copy, so nobody can swap the model after the check. Core keeps its
  scratch files for a job in `jobs/<id>` under the same folder and deletes them after a successful upload.
- **The owner's voice side** has no part in the factory.

### The flow for one video

1. **Script.** Core asks the NVIDIA NIM chat model for a script as JSON. The prompt carries the brief and
   one angle, and asks for 4 to 6 scenes. Core then checks the reply, and a script that fails any check is
   thrown away and asked for again, up to three times, after which the job fails. The checks are: 3 to 7 scenes;
   each narration 10 to 200 characters and each picture description 5 to 300; at most 1000 characters of
   narration in total (about 60 seconds spoken); a title of 3 to 100 characters and a description of at most 400;
   no markup characters and no web addresses; none of the "never say" phrases; and every number in the script
   must appear in the brief's name, "What it is" text, allowed claims or the chosen angle.
2. **Clips or pictures.** One moving clip per scene from the owner's ComfyUI (see "Moving clips" below). If that
   fails, or ComfyUI is not running, one picture per scene from the NVIDIA NIM image model. The default is
   `black-forest-labs/flux.2-klein-4b`, and if it refuses, `black-forest-labs/flux-3-image-klein` is tried.
   Every picture prompt ends with a rule against text, letters, logos, watermarks, real people and faces.
   A busy image service (HTTP 429 or 5xx) fails the job with a fixed reason. A black picture marked
   `CONTENT_FILTERED` counts as no picture, so it is never used.
3. **Narration.** Kokoro reads each scene aloud with the voice `am_michael` (24 kHz, 0.45 seconds of quiet
   after each scene).
4. **Captions.** An ASS subtitle file, shown in bursts of five words spread over each scene.
5. **Render.** ffmpeg (from `imageio-ffmpeg`) turns each scene into a clip (a ComfyUI clip is played forward and
   back and smoothed to 30 frames per second; a picture is slowly zoomed) with its captions
   burned in, then joins the clips with the narration, without encoding the picture again, into one 1080x1920 file at 30 frames per second, H.264 video and
   AAC audio. It runs at below-normal priority, and each ffmpeg run may take at most 15 minutes. Core then
   stores the file's SHA-256.
6. **Upload.** YouTube resumable upload with `status.containsSyntheticMedia=true` and
   `selfDeclaredMadeForKids=false`. The description says the video is made with AI.
7. **Text.** Core texts the owner the link.

### Moving clips from the owner's ComfyUI (added 2026-12-23)

Why: on 2026-12-22 NVIDIA's free FLUX.2 klein endpoint answered HTTP 200 with a black picture marked
`CONTENT_FILTERED` for every harmless prompt tried. So the owner's own ComfyUI on this laptop makes the clips, and
NVIDIA pictures are the fallback. On 2026-12-30 both of its models still blocked every prompt (others report the
same since about 19 December), so for now a video needs ComfyUI.

- Code: `ahmad/core/comfy.py`. Setting `AHMAD_COMFY_URL`, default `http://127.0.0.1:8188`. The value `off` turns it
  off (a blank line in the staging file leaves the imported value as it was). Only an `http://127.0.0.1:<port>` address is accepted; any other value counts as blank. Core uses `httpx`
  only, with no proxy and no key, and nothing leaves the laptop.
- ComfyUI lives in `C:\ComfyUI` on the owner's account. When there is a video to make and it is not running, core has
  hands open "ComfyUI" from the Start menu: a shortcut that starts it at low priority, minimised, with the options below. It needs the custom nodes ComfyUI-AnimateDiff-Evolved and ComfyUI-VideoHelperSuite.
- One clip per scene: SD 1.5 (DreamShaper 8) with AnimateDiff and the LCM LoRA, 384x672, 16 frames at 8 a second.
  The clip is played forward and back, and ffmpeg smooths it to 30 frames per second (step 5).
- A character is not the same from one scene to the next.
- It is slow without a GPU. With 4 steps and the two start options below, a scene took 8 to 10 minutes on
  2026-12-24, so a video of 4 to 6 scenes takes roughly 35 to 60 minutes. With 6 steps it was 14 to 17, and the
  owner's earlier script measured 18 to 21 with neither option. Memory is tight: 0.35 to 0.9 GB stayed free.
- Start options in that shortcut, after `--cpu --disable-auto-launch`: `--fp16-unet` (the model takes half the memory; without it
  a small test left 0.04 GB free) and `--use-pytorch-cross-attention` (about 20% less time per step).
- One clip may take at most 45 minutes. "Stop" cancels the running clip.
- If ComfyUI is not running, or a clip fails, the whole video is drawn as pictures with NVIDIA, as before. But when
  at least half of its clips are made, those are used a second time for the scenes that miss one.
- No ComfyUI prompt and no server text is put in an error or a log.
- The tests use a fake ComfyUI (`tests/test_comfy.py`). On 2026-12-23 a shortened clip (8 small frames, 1 step)
  was made through the real ComfyUI with this code, and the renderer joined real full-size clips correctly.

### The brief (what stops Ahmad inventing claims)

The flow does nothing until `brief.md` exists and is complete, and the owner is texted once about a missing
or incomplete brief. The file has a first-level heading holding the app's name (`# Name`), then `## URL`
(must start with `https://`), `## What it is`, `## Allowed claims` (a list), `## Never say` (a list),
`## Angles` (a list; "Learning from results" below says which one a video takes) and optionally `## Style` (for the pictures).
The script may use only the allowed claims. "Make videos for Laree" has Ahmad write this file (SPEC-laree.md).

### Rules the code keeps

- No limit on videos a day (owner, 2026-12-24; it was 3 a day, one every 8 hours). The next one starts
  a few seconds after the last is up (about 10 minutes when something waits for another try), so only the time to make one and the platforms' own limits
  (section 3) count. A platform that refuses fails that video or post, with the reason. After a failed video the next
  waits 8 hours, and 24 after three in a row, so a refusal or an outage is not hammered. The same file
  (by SHA-256) is never uploaded twice. Nothing is made or uploaded while Ahmad is halted
  ("stop" halts it). A halt that arrives during a pass also stops the next post and the next upload from
  starting; they wait, spend no try, and carry on after a resume.
- A render cut off by a restart or by "stop" is no failure: its script and finished clips are kept, and the next
  pass carries on with it (but three in a row cut off by the service stopping are one failure). When anything in the brief
  but its list of angles has changed since, or the angle itself is gone, they are thrown away and a new script is written. When ComfyUI is not running at that
  point, the video waits for it, for up to a day after it was begun. A render that is
  ready is uploaded with 3 tries one after the other, then one every 8 hours; the video is kept
  meanwhile, and after the sixth failure the job fails.
  If YouTube may already have the whole file (the reply was lost, or named no video), the job fails at once
  and is never sent again; the reason tells the owner to check the channel.
- A failure is texted once until an upload works again, or every time when the owner has to check whether it is
  public after all; that one is kept and sent again if Telegram could not be reached. With a fixed reason only: never a prompt, a script, a key or server text.
- Pictures never ask for text, logos or real people, and clips ask for scenery with no humans
  (the fast LCM sampler ignores a negative prompt, so faces, letters or logos can still appear in a clip).
- Privacy comes from `YOUTUBE_PRIVACY`, which defaults to `private`. Only `private`, `unlisted` and `public`
  are accepted. The first uploads stay private while the owner checks them, and the owner then sets
  `YOUTUBE_PRIVACY=public`.
- After each upload Ahmad texts the owner the link.
- Sign-in: `python -m ahmad.core.youtube login` (the owner's terminal, scopes `youtube.upload` and `youtube.readonly`, like the
  calendar login). Settings `YOUTUBE_CLIENT_ID`, `YOUTUBE_CLIENT_SECRET`, `YOUTUBE_REFRESH_TOKEN`.
- The only file core uploads is the `video.mp4` it rendered itself in its own job folder.
- Nothing is logged except ids, states, timings and error classes.

### Learning from results (owner's yes 2026-12-24)

- **What is read.** Once a day `videos._learn` asks the YouTube Analytics API (`reports.query`, one call per video,
  `filters=video==<id>`) for `engagedViews` and `averageViewPercentage`. Each video is read once, for its first
  week, so an older video has no head start. It is read 12 days after the upload, because YouTube takes up to 72 hours to
  count, and no later than 30 days after. An answer without rows means nobody watched it. Only videos uploaded
  while `YOUTUBE_PRIVACY` was `public` count: a private one gets no views whatever its angle. Core notes that at the
  upload, so videos uploaded before this version, or by an older one after a rollback, are never read.
- The first week is YouTube's own seven reporting days (Pacific time), from the day of the upload. After two minutes a
  reading starts no new request, and what is left waits for the next day. Uploads wait only for the request that is
  still running then.
- **The score** of a video is its views times the share watched. The score of an angle is the middle one (median) of
  its videos from the last 60 days, so one lucky video does not decide. An angle counts from 5 results on.
- **The choice.** Until an angle has 5 results and a score above zero, the angles take turns, as before. After that every third
  video still takes the next angle in turn, and the others are drawn at random, weighted by score. An angle without
  enough results is taken as an average one, so a new angle neither takes over nor is left out.
- An angle is known by its text (`videos.about`): moving it in the brief changes nothing, rewording it starts it afresh.
- **The weekly text** gives the number of videos of the last month that were read, their views and the best and the weakest angle. It goes out with a
  day's reading, at most once in 7 days, and not at all when nothing could be read.
- **When the numbers cannot be read** (an older sign-in, or the API is not turned on) videos go on as before, and
  the owner is told once how to fix it.
- The new permission, `youtube.readonly`, lets core see the account's YouTube data, not only these numbers. Core asks
  for nothing else. The numbers stay in core's own database.
- Not tried against a real channel: the query follows Google's pages, and the sign-in runs it once as a check.

### When it runs

`video_loop` in `ahmad/server.py` runs every 10 minutes, and only when YouTube is configured. A pass that
finishes a render goes straight on to upload it. There is no new scheduled task.

### States (table `videos`, schema 8 adds `about`, `public`, `views` and `watched`)

`making` (script, pictures, voice and render are in progress) -> `rendered` (the video exists and its hash is
stored) -> `uploaded`, or `failed` (a step failed, the same file had
already been uploaded, YouTube may already have it, or all 6 upload tries failed).

### Not verified against live services

NVIDIA image endpoints (the request shape of FLUX.2 klein is a documented guess; the first live run goes
through core), a full-length video of ComfyUI clips made from core's own account, the Kokoro voice and
the ffmpeg render on core's account (the tests use fakes for them), YouTube upload against a real channel, and
the first public video. First live upload: private.

## 8. Crossposting (Instagram, Facebook, TikTok), asked for 2026-12-21

The owner asked for the finished videos of section 7 to go to Instagram, Facebook and TikTok as well. The order
is: YouTube first (section 7, built), then Facebook Page and Instagram together (they share one Meta developer
app), then TikTok. It is coded, and no account or app was tried. As in section 3,
"verified" means the official page named in the line said it; everything else is marked "unverified". Where this
section disagrees with section 3, this section is newer. In particular, section 3 worried about a public hosting
place for an Instagram `video_url`; that worry only applies if the resumable upload below does not work.

### Rules for all three platforms

- Nothing is posted to a platform until the owner lists it in `CROSSPOST_TO`, and nothing at all until
  `YOUTUBE_PRIVACY=public`, so the owner has already checked the first video privately on YouTube. Facebook and
  Instagram posts are public from the first one: a private or draft state for them is unverified (below) and is
  not used. TikTok posts stay `SELF_ONLY` (visible only to the owner) until the app is audited and the owner
  changes `PRIVACY`. The owner switches the platforms on one at a time.
- Every post is labelled as made with AI. The caption always says so. Platform AI labels are used where the
  platform offers one: TikTok has the `is_aigc` flag (below); for Facebook and Instagram the API field for an AI
  label is unverified.
- The same hash rule as YouTube applies: core keeps the SHA-256 of every file it posts on each platform and
  never posts the same file twice to the same platform; nothing while Ahmad is halted. There is no daily cap of
  its own: a platform over its limit refuses, and that post is given up after 3 tries.
- Each platform gets its own module, like `ahmad/core/youtube.py`, with a one-time login that the owner runs in
  the owner's terminal. Ahmad never creates an account or a developer app and never types a password: the owner
  creates every new account and developer app and types the secrets.
- No new dependency: `httpx` only.
- Every outside service must still be free (section 2). None of the pages read states a fee, but that does not
  prove the services are free, so cost is unverified.
- How the three posts of one video are tracked (for example one row per platform in a new table) is not decided.

### Facebook Page Reels (verified: https://developers.facebook.com/docs/video-api/guides/reels-publishing)

- Start: POST `graph.facebook.com/{page-id}/video_reels` with `upload_phase=start`. The answer holds a
  `video_id` and an `upload_url`.
- Upload: POST the file to `rupload.facebook.com/video-upload/{version}/{video-id}` with the headers
  `Authorization: OAuth {page-token}`, `offset: 0` and `file_size`.
- Finish: POST `video_reels` again with `upload_phase=finish` and `video_state=PUBLISHED`.
- Permissions: `pages_show_list`, `pages_read_engagement` and `pages_manage_posts`, used with a Page access
  token.
- Video: 3 to 90 seconds, 9:16, at least 540x960, 24 to 60 frames per second. The factory's videos (up to about
  60 seconds, 1080x1920, 30 frames per second) fit.
- Limit: 30 API-published posts per 24 hours.
- Unverified: how to post a Reel as a draft or private for the first check (values of `video_state` other than
  `PUBLISHED`, or a Page audience setting).

### Instagram Reels (verified: https://developers.facebook.com/docs/instagram-platform/content-publishing)

- Needs an Instagram professional account connected to a Facebook Page.
- Create a container: POST `/{IG_ID}/media` with `media_type=REELS` and `upload_type=resumable`.
- Upload: POST the bytes to `rupload.facebook.com/ig-api-upload/{version}/{container-id}` with
  `Authorization: OAuth`, `offset` and `file_size`.
- Wait: poll `status_code` until it is `FINISHED`, about once a minute and for up to 5 minutes.
- Publish: POST `/{IG_ID}/media_publish`.
- The page says resumable upload is only for apps that have implemented Facebook Login for Business. The exact
  call that starts the upload session was garbled in what was read, so it must be checked against the endpoint
  reference before anything is built.
- So a public video URL is not needed if resumable upload works, which replaces the earlier worry about public
  hosting. To be verified on the first live post. If it does not work, the `video_url` method of section 3 needs
  a public place for the file, and free public hosting is unverified.
- Limit: 100 API-published posts per 24 hours. The carousel section of the same page says 50. This is
  unresolved; a post over it is refused and given up after 3 tries.
- Unverified: how to keep the first Reel private.

### Meta, both platforms (unverified)

- Whether an app in Development mode can publish for people who hold a role on the app, without App Review.
- Token lifetimes and how to refresh them.
- The owner creates one Meta developer app for both platforms, so one login may serve both modules. This is not
  decided.

### TikTok (verified: https://developers.tiktok.com/doc/content-posting-api-get-started and its reference pages)

- Direct Post with `FILE_UPLOAD`: first POST `open.tiktokapis.com/v2/post/publish/creator_info/query/`. Then POST
  `/v2/post/publish/video/init/` with `post_info` (`privacy_level`, `brand_content_toggle`,
  `brand_organic_toggle`) and `source_info` (`FILE_UPLOAD`, `video_size`, `chunk_size`, `total_chunk_count`).
- Upload: PUT the chunks to the `upload_url` with a `Content-Range` header. Chunks are 5 to 64 MB, the final chunk
  may be up to 128 MB, and a file under 5 MB goes up whole.
- Finish: poll `/v2/post/publish/status/fetch/` until the status is `PUBLISH_COMPLETE`.
- Limit: 6 init requests per minute per token.
- Unaudited apps can only post `SELF_ONLY` (private) and for up to 5 users per 24 hours, with about 15 posts per
  day per account. Source: https://developers.tiktok.com/doc/content-sharing-guidelines. How long an audit takes
  is unverified. The private-only rule fits the first-post rule above.
- Tokens: the access token lasts 2 hours and the refresh token 180 days. Each refresh returns a new refresh
  token that must be stored. Source: https://developers.tiktok.com/doc/oauth-user-access-token-management. The
  existing Google sign-ins read a fixed refresh token from settings, so where a changing one is kept is an open
  design point.
- The optional `is_aigc` flag labels AI-generated content. Core sets it on every post.
- The guidelines require a consent declaration and a manual choice of privacy with no default. How that fits a
  poster that runs without anyone present is unverified, and it must be resolved before TikTok is built.

### How crossposting is built (2026-12-21)
- **Switch.** `CROSSPOST_TO` lists the platforms (`facebook`, `instagram`, `tiktok`). A platform is used only if it
  is listed and all of its own settings are filled in. The default is empty (`off` also means none), so nothing is posted anywhere until the
  owner switches a platform on, after checking the first video privately on YouTube.
- **Modules.** `ahmad/core/meta.py` (Facebook Page Reel and Instagram Reel, file upload, a one-time `login` that
  turns a short-lived token from Meta's Graph API Explorer into the Page token and, when the Page has a linked
  Instagram account, the Instagram id; without one it writes `META_INSTAGRAM_ID=none`, so Facebook alone is set
  up and an older Instagram id is replaced on import),
  `ahmad/core/tiktok.py` (Direct Post, file upload, always `SELF_ONLY` until the owner changes `PRIVACY` after an
  audit; the rotating refresh token is kept in core's `state` table under `tiktok.refresh`), and
  `ahmad/core/crosspost.py` (the list of platforms). Each platform offers `post(s, conn, path, title,
  description, *, transport=None) -> id` and raises `oauth.Unreadable` with a fixed reason on failure.
- **Only after YouTube is public.** Crossposting starts only once `YOUTUBE_PRIVACY=public`, so the first video is
  checked privately on YouTube first, and videos made while it was private are never crossposted afterwards.
  Waiting posts are not tried while the setting is back on private or unlisted, but a waiting post for a platform
  that was removed from `CROSSPOST_TO` (or is no longer set up) is failed at once, in any state. A platform that is switched on but
  not set up gets one text ("... is switched on but not set up, so the video was not posted there"), and another
  only if it was set up in between.
- **Loop.** After a public YouTube upload, `videos.py` adds one `posts` row (schema 6) for each switched-on platform,
  in the same transaction that marks the video uploaded, so a stop in between cannot lose them. Each
  tick tries every waiting post once, up to 3 tries, 10 minutes apart. A post is marked `posting` first, so one cut
  off by a restart is never retried blindly (the video may already be up); the owner is told to check the
  platform. The video's work files are deleted when no post is waiting or running. The owner is texted once when a
  post lands and once per run of failures per platform.
- **Still unverified, to settle on the first real post:** whether Meta lets an app in Development mode publish
  without App Review, how long the Page token lasts, the exact start call for Instagram's resumable upload,
  whether TikTok accepts a loopback redirect, and TikTok's refresh-token response field names.
