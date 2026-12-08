# Posting setup

Watermelon Seeds posts through each platform's official API, using developer apps you own.
Create each once; then connect accounts per workspace from the top of the workspace page.
Only approved clips can be posted.

## YouTube Shorts
1. Google Cloud Console → new project → enable **YouTube Data API v3**.
2. OAuth consent screen: External, add yourself (and client Google accounts) as test users.
3. Credentials → Create OAuth client ID → **Desktop app**. Copy the client ID and secret into
   Watermelon Seeds → Settings → Posting apps.
4. In a workspace click **+ YouTube** and sign in; on Google's screen pick the channel.

Limits: each upload costs about 1,600 of the default 10,000 daily quota units (about 6 uploads/day).
Uploads from an unverified project stay **private** until Google completes an API audit
(request it from the YouTube API Services audit form). Scheduled posts use YouTube's own
scheduler, so they go out even when the Mac is off.

## TikTok
1. developers.tiktok.com → Manage apps → create an app, platform **Desktop**.
2. Add **Login Kit** and **Content Posting API** (enable Direct Post). Scopes:
   `user.info.basic`, `user.info.stats`, `video.list`, `video.upload`, `video.publish`
   (the stats and list scopes are for performance tracking; reconnect TikTok accounts after adding them).
3. Redirect URI: `http://localhost:8765/callback/`
4. Copy the client key and secret into Settings → Posting apps, then **+ TikTok** in a workspace.

Limits: until TikTok audits the app, direct posts can only be **Only me** (private).
"Send to TikTok drafts" works without the audit: the video lands in the TikTok app's inbox
and you finish posting it there. Scheduled TikTok posts go out while Watermelon Seeds is open, or with it closed if background running is on (see below).

## Instagram Reels
Needs an Instagram **Professional** (Business or Creator) account linked to a Facebook Page.
1. developers.facebook.com → create an app of type **Business**; add **Instagram** with
   **Facebook Login for Business**.
2. Get a token with `instagram_basic`, `instagram_content_publish`, `instagram_manage_insights`,
   `pages_show_list`, `pages_read_engagement`, `business_management` (without insights you only get likes and comments):
   - Best for clients: in Meta Business Manager, have the client share their Page and
     Instagram account with your business, create a **system user**, assign it the assets,
     and generate a token (system-user tokens do not expire).
   - Quick test: Graph API Explorer with your app, then extend it to a long-lived token (60 days).
3. In a workspace click **+ Instagram**, paste the token (and the username if it manages several accounts).

Limits: Instagram allows a limited number of API posts per account per 24 hours.
Using the app with accounts you don't own requires Meta **App Review** for those permissions.
Scheduled Reels go out while Watermelon Seeds is open, or with it closed if background running is on (see below).

## Performance tracking
Watermelon Seeds fetches views, likes, comments, shares and saves for posted clips: hourly during a
post's first day, every 6 hours for the first week, daily for a month, then weekly, plus follower
counts every 6 hours. It runs while the app is open (and on **Refresh stats**).
YouTube views come from the YouTube Data API (no shares or watch time without the Analytics API).
TikTok posts sent to drafts can't be tracked until you link the published video: click the
"in drafts · link video" chip on the clip and paste the TikTok link.

## Playbook (learning loop)

Once a workspace has 6 posts with 24-hour numbers, Watermelon Seeds suggests a playbook in the Performance tab. Each suggestion shows its evidence; a pattern needs at least 3 posts and a 1.2× lift over each platform's median. Untick anything you don't want, then choose **Use this playbook**. New clips then follow it: Grok is told which moment types and hook styles work, clip length targets the best-performing range, and the Post dialog offers the best posting times. One clip per video is kept as a different style, so the system keeps testing. The panel compares clips made with the playbook against earlier ones once 3 of each are 24 hours old. Type-based ranking needs a Grok key.

## A/B tests (hook and caption styles)

In the Performance tab, **Start a hook test** or **Start a caption test** and pick two or three styles. Each new clip in the workspace is given one of them, keeping the groups even; the clip card shows which. Styles are compared across clips, not by posting one clip twice, which platforms treat as duplicate content.

- **Hook styles:** question, bold claim, curiosity gap, number, talk to 'you', story opener. Grok writes each clip's on-screen hook in its assigned style, so hook tests need a Grok key, and the hook must be shown on screen (on by default; see Edit workspace).
- **Caption styles:** Bold, Karaoke (the spoken word lights up), Pop (one or two big words), Clean (sentence case on a dark box).

Each clip's score is its 24-hour views compared with each platform's usual, averaged across the platforms it went to. Results are checked only at 8, 16, 24, 32 and 40 rated clips per style, using a permutation test with a strict threshold at each check, so checking often can't produce a false winner. A style wins when it leads every other by at least 10% and the gap is very unlikely to be chance; after 40 clips per style without that, the test ends as "no reliable difference". You choose whether to make the winner the workspace default. One hook test and one caption test can run at the same time.

## Background running

Settings › Background › **Keep posting and tracking while Watermelon Seeds is closed** installs a small macOS launch agent (`~/Library/LaunchAgents/com.watermelonseeds.scheduler.plist`). Every 5 minutes it runs `engine/ws.py tick`, which:

- posts anything due (TikTok and Reels schedules; YouTube schedules itself),
- refreshes stats on their usual timetable (hourly on a post's first day, then less often),
- checks A/B tests and playbook suggestions once new stats arrive,
- shows a macOS notification when a post goes out or fails, or a test result or playbook is ready (can be turned off).

It runs as you, only while you're logged in and the Mac is awake; a run missed during sleep happens when it wakes. macOS shows a "Background item added" notice when it's turned on, and lists it under System Settings › General › Login Items, where it can also be switched off. Runs are logged to `~/Library/Application Support/WatermelonSeeds/logs/scheduler.log`. The app and the agent can't post the same thing twice or fetch stats at the same moment. If you move the project folder, turn background running off and on again.

