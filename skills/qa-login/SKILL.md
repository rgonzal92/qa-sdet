---
name: qa-login
description: Sign in to the QA app once in qa-sdet's own browser profile (the user does SSO + MFA in a browser window); later runs reuse that login, in a browser kept open between runs. Use when the user asks to log in or sign in to the QA app, or after qa-sdet said to run /qa-sdet:qa-login.
argument-hint: "[--reset]"
---

Sign in: $ARGUMENTS

1. Read `qaBaseUrl`, `ssoHost` and `browser` from `~/.config/qa-sdet/config.json`. If the file is missing, or `browser` is missing or not one of chrome, msedge, firefox, webkit, read `${CLAUDE_SKILL_DIR}/../../references/run-setup.md` and follow its Config section.
2. With `--reset`: `qa-mem session-reset` first (it asks before it deletes this app's saved sign-in; a no stops here). Use it when a sign-in keeps failing or another account should sign in.
3. One call: `qa-mem browser-open --session qa-login --headed '<qaBaseUrl>'`. It closes the warm run browser first (a profile opens in one browser only) and opens this app's own profile. If it fails, show its first stderr line and stop, with the fix: for `browser profile in use`, `qa-mem session-close`, then retry (never `--isolated`: it has no login); for `can't start` or `tool failed`, run `qa-mem doctor` and show the fix it prints (often `playwright-cli install-browser <browser>`).
4. Tell the user: "Complete SSO + MFA in the browser window, wait until the app's home page loads, then reply `done`." Then wait for `done`: the user enters credentials and MFA codes in the browser themselves; they never pass through you.
5. On `done`, one call: `qa-mem login-finish`. It checks the window is signed in, hands its session to the headless browser runs use (left open, warm), closes the window and deletes the sign-in page's captures. Exit `1` saying `still on the sign-in page`: the window is still open; tell the user to finish there and reply `done`, then run it again. Any other exit `1`: the sign-in didn't carry over; say so and to run `/qa-sdet:qa-login` again. Exit `2`: show stderr and stop. Exit `0`: say "Signed in. qa-sdet keeps this browser open between runs (it closes after 8 idle hours, or with `qa-mem session-close`) and reuses the sign-in until the app's session expires; then qa-sdet asks you to sign in again. Next: /qa-sdet:qa-inbox for your tickets."
