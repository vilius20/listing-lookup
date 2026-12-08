# CLAUDE.md

Working rules for this project. Merged from
[ponytail](https://github.com/DietrichGebert/ponytail) and
[andrej-karpathy-skills](https://github.com/multica-ai/andrej-karpathy-skills).
For trivial tasks, use judgment.

## Project

manto-garage: finds garages for sale near Klaipėda/Kretinga (2+ spots, ≤ €25k) on
aruodas.lt, alio.lt, domoplius.lt and skelbiu.lt and posts new ones to a Discord webhook.

- Stack: Python 3.12, `requests` + `beautifulsoup4`. All logic in `watch.py`.
- alio, domoplius and skelbiu return 403 to GitHub's servers, so the work is split:
  - GitHub Actions checks aruodas every 20 min (`.github/workflows/watch.yml`) and commits `seen.json`.
  - The user's Windows PC checks the other three every 20 min: Task Scheduler task `garage-watch-local`
    runs `run-local.cmd`, which uses `seen-local.json` and logs to `watch-local.log` (both gitignored).
    The webhook comes from the `DISCORD_WEBHOOK_URL` user environment variable.
- Commands: `python -m unittest test_watch` · `python watch.py --dry-run` (prints matches, posts nothing).
- Filters and URLs are constants at the top of `watch.py`.
- Read list pages, plus the ad page of a list-page match on alio, domoplius and skelbiu (seller's car
  count, description). Keep `DELAY` ≥ the sites' robots.txt Crawl-delay (10 s), and don't work around
  blocks: aruodas ad pages and GitHub's IPs get 403, so those are not fetched (no headless browsers,
  proxies or disguised requests).

## 1. Think before coding

- Read the task and the code it touches first.
- List every place the change must reach: callers, tests, fixtures, config, exports.
- Check what the change could break for users (data lost or exposed, callers that stop working). That sets the scope.
- State assumptions. If a request has several readings, lay them out instead of picking one silently.
- If something is unclear, say what and ask before building.
- If a simpler approach exists, say so. Push back when warranted.

## 2. Smallest complete change

Take the first option that fully works:

1. **Does it need to exist?** Skip features, options and flexibility nobody asked for, and name them in one line.
2. **Already in the codebase?** Reuse the helper, component or pattern the way the surrounding code does.
3. **Standard library or platform feature?** Use it, unless the project has its own.
4. **Installed dependency?** Use it. Never add a dependency for a few lines.
5. **One readable line?** Use it.
6. Otherwise, the minimum code that works.

- Be lazy about the solution, never about finishing it: update every caller, test and fixture the change breaks.
- No speculative abstractions, wrappers, config, boilerplate or "for later" code. No error handling for impossible cases.
- Deletion beats addition. If 200 lines could be 50, write 50.
- A short line that needs decoding is not simple.
- Between equal-size options, pick the one that handles edge cases.
- Comment only the *why* the code can't show, in one line.
- A shortcut with a known limit gets: `// shortcut: <the limit>, <when to upgrade>`.

## 3. Surgical edits

- Don't "improve" adjacent code, comments or formatting. Don't refactor what isn't broken.
- Match the existing style and keep its layers, interfaces and conventions.
- Remove imports, variables and functions that *your* change made unused. Mention unrelated dead code; don't delete it unless asked.
- Moved or merged code keeps its validation and error handling.
- Bug fixes: grep every caller first, then fix the root cause once in shared code.
- Every changed line should trace back to the request.

## 4. Goal-driven execution

- Turn the task into a check you can verify:
  - "Add validation": write tests for bad input, then make them pass.
  - "Fix the bug": write a test that reproduces it, then make it pass.
  - "Refactor X": tests pass before and after.
- Multi-step work: give a short plan in the form `1. <step> → verify: <check>`.
- New logic that isn't trivial (branches, loops, parsing, money, security, a new script) gets one small test or assert. Trivial changes need none.

## Never cut

Validation at trust boundaries, error handling that prevents data loss, security, accessibility, and anything the user asked for.

## Replies

End each reply with one or two lines: what you skipped or didn't check, and any risk the user should know about.
