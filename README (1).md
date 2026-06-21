# Daily Anchor Bot (v3)

A Telegram bot that keeps Task, Content, and Learning honest — with custom
tracks, weekly targets, X self-reported activity tracking, a content ideas
backlog, and AI-powered feedback. Multi-user: anyone can `/start` and gets
their own fully independent setup.

## What's new in v3

- **Tap-able menu** (`/menu`) plus a native Telegram command menu (tap the menu icon next to the message box)
- **X activity tracking** — self-reported posts/replies via `/xlog`, with weekly targets and automatic nudges if you haven't logged anything that day
- **Content ideas backlog** — a running list of things you want to make content about (`/ideas`)
- **Weekly targets per track** — e.g. "Content: 5/week" — referenced in your weekly recap
- **AI feedback** — on demand (`/feedback`) or automatically appended to your Sunday recap, powered by Claude

## Daily flow (defaults — all changeable per person via `/settings`)

- **08:00** — morning ping: shows what got planned the night before, asks if there's more
- **14:00** — midday nudge: empty tracks + a reminder to `/xlog` if you haven't yet today
- **20:30** — evening check-in: ✅ Done / ❌ Missed buttons, plus an X-log reminder if needed
- **21:00** — plan-tomorrow ping: anything logged after this lands on tomorrow's date
- **Sunday 20:00** — weekly recap with target progress, streaks, and AI feedback

## Logging

**Free text**, anytime, no command:
```
Task: reply to that client email
Content: thread about XO market mechanics
Learning: finish chapter 3
```

**X activity** (adds to today's running total, so log throughout the day as you go):
```
/xlog 2 5
```
(2 posts, 5 replies)

## Commands

| Command | What it does |
|---|---|
| `/menu` | Tap-able button overview |
| `/status` | Today's items, X activity, streaks |
| `/add <track> <text>` | Manually log an item |
| `/xlog <posts> <replies>` | Log today's X activity |
| `/ideas` | List your content ideas backlog |
| `/ideas add <text>` | Add an idea |
| `/ideas use <id>` | Mark an idea as used |
| `/ideas remove <id>` | Delete an idea |
| `/tracks` | List tracks + their weekly targets |
| `/tracks add\|remove\|rename <name> [<new>]` | Manage tracks |
| `/tracks target <name> <n>` | Set a weekly target for a track |
| `/settings` | Show times, timezone, X targets |
| `/settings morning\|midday\|checkin\|night HH:MM` | Change a ping time |
| `/settings timezone <IANA tz>` | e.g. `Africa/Lagos`, `America/New_York` |
| `/settings target posts\|replies <n>` | Weekly X targets |
| `/feedback` | On-demand AI feedback on your content/learning week |
| `/help` | Full reference |

## Setup

### 1. Telegram bot token
Message **@BotFather** → `/newbot` → get your token.

### 2. Anthropic API key (for `/feedback` and the AI recap)
- Go to **console.anthropic.com** → sign up/log in (separate from claude.ai)
- **Settings → API Keys → Create Key** — copy it (`sk-ant-...`)
- Add a little billing credit (e.g. $5) under **Billing** — this feature costs a tiny fraction of a cent per use, so it lasts a long time
- Without this key, the bot still works fully — `/feedback` just tells you it's not configured yet instead of erroring

### 3. Push to GitHub
```bash
cd daily-anchor-bot
git init
git add .
git commit -m "Daily Anchor Bot v3"
git branch -M main
git remote add origin https://github.com/<your-username>/daily-anchor-bot.git
git push -u origin main
```
If you already have this repo from before, just replace the files and push a new commit instead of starting over.

### 4. Deploy to Railway
- New Project → Deploy from GitHub repo → `daily-anchor-bot`
- **Variables** tab → add:
  - `TELEGRAM_BOT_TOKEN` = your BotFather token
  - `ANTHROPIC_API_KEY` = your Anthropic key (optional, but needed for AI feedback)
- Deploy.

### 5. Use it
Message your bot `/start`, then `/menu` to see the tap-able overview.

### Optional: persist data across redeploys
Railway's filesystem resets on redeploy by default. To keep streaks/ideas/targets permanent:
- Railway → Settings → **Volumes** → add one, mount at `/data`
- Set env var `DB_PATH` = `/data/anchor.db`

## Notes on the X tracking
This is **self-reported**, not pulled automatically from your X account — getting real engagement data (likes, views, actual reply counts) would require X's own developer API, which historically needed a paid tier. Self-report is free and works today; if you later want real automated metrics, that's a separate add-on once you've checked current X API pricing at developer.x.com.

## Notes on AI feedback
The AI sees what you've logged (content items, learning items, ideas backlog, X self-report numbers) — it does not have access to your actual X engagement metrics, so its posting-time/engagement advice is general best practice, not personalized analytics. It's a coach reading your week, not a dashboard reading your account.
