# DEPLOYMENT: Fantasy Football Draft App

Where this app runs, what it costs, how to deploy it and how it is backed up.
Last checked: 2026-12-23. Master list of every app: `C:\Users\jrasa\AI Projects\_reports\INFRASTRUCTURE_INVENTORY.md`.

## At a glance

| | |
|---|---|
| Live address | https://fantasyfootballdraftapp-lac.vercel.app (checked 2026-12-23: 307, sends you to the sign-in page, as expected) |
| Host | Vercel Hobby, project `fantasy_football_draft_app` (`.vercel\project.json`) |
| Database | Supabase Free. Migrations are in `supabase\migrations\`. |
| Cost | Free |
| Accounts | Vercel the-sars11 (Hobby); Supabase the-sars11 (Free) |

## How to deploy

- Hosted on Vercel from the `master` branch (`AGENTS.md`).
- Whether a push to `master` deploys automatically is UNVERIFIED. Confirm on the live address after any push.
- Deploy checklist for any Vercel app: section 8 of the master list.

## Settings and secrets

All are set in the Vercel project, never in a file. Names are listed in `.env.example`:
- `NEXT_PUBLIC_SUPABASE_URL`, `NEXT_PUBLIC_SUPABASE_ANON_KEY`, `SUPABASE_SERVICE_ROLE_KEY`
- `ANTHROPIC_API_KEY` (optional AI, costs money when used, needs Joe's approval)
- `GOOGLE_SHEETS_API_KEY`, `NEXT_PUBLIC_APP_URL`
- `DEV_MODE` and the `DEV_USER_*` values are for local work only.

## Depends on

- Live picks come from the deployed auctioneer app (https://fantasy-auction-auctioneer.vercel.app) through `src\app\api\auctioneer-feed\route.ts`.

## Backup

- None on record. Supabase's free plan has no backups, pauses a project after 7 days of low activity, and lets you restore it for up to 1 year (https://supabase.com/docs/guides/platform/free-project-pausing).

## Open items

1. Whether the Supabase project is paused or active is UNVERIFIED (needs Joe to sign in to Supabase).
2. Save a database export.
