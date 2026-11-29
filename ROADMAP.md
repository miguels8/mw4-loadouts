# MW4 Loadouts roadmap
1. (mw4-webapp-r3, DONE 2026-11-16) Phone app on GitHub Pages: seed data, tested unlock engine, no-AI refresher, UI, CI, daily refresh, reviewed PR, live proof.
2. Infil early builds exist for 7 of 30 guns today (other Infil pages return 404 or have no early build); the refresher picks up new ones automatically.
3. (mw4-app-inline-levels, DONE 2026-11-16) Level + prestige controls on every gun card, one shared profile with My levels.
4. Later, Miguel's decision: retire the Google Sheet builder.
5. (mw4-build-variants, DONE 2026-11-17) Every real published meta build per gun as a button with "Best for" modes, a setup for every level (ladder), next-upgrade line, strategy notes, 3-hourly no-AI refresh with a red 24 h banner and a #alerts alarm, patch-triggered Opus review. Next: Opus reviews after every balance patch and monthly (timer files the card); Miguel checks the fixes before they go live.
[by:claude-sonnet-5-5/mw4-webapp-r3]
6. (mw4-refresh-fix, DONE 2026-11-17) The 3-hour refresh runs and reports: heartbeat push fixed (duplicate auth header root cause), `mw4-kick` MiguelPC timer restarts a skipped GitHub slot when the last check is over 3.5 h old, red banner and #alerts alarm at 7 h instead of 24 h. Next: none; watch `systemctl --user list-timers mw4-*`.
[by:claude-sonnet-5-5/mw4-refresh-fix-20261117]
7. (mw4-refresh-unstick, DONE 2026-11-29) The app updates again after 10 stale days: the deploy no longer waits on a push to protected `main` (data lands through a bot pull request after the deploy), Infil's renamed headings and level-less parts parse again, the stale alarm also compares the live site and `main` with the heartbeat, and the strategy timer lands its notes through a pull request too. Next: none; watch #alerts and `gh run list -R miguels8/mw4-loadouts`.
[by:claude-sonnet-5-5/mw4-refresh-unstick-20261129]
