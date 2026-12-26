# Master of Starbour on the web

The game at **https://starbour.selpha.com**: the same engine as the Windows build, played in a
browser. Sign in with Google or with an email and password. The owner's addresses play without a
limit; everyone else gets 5 hours of play time a calendar month.

Nothing under `starbour/` was changed to make this. The web version is a thin layer around it.

## How it fits together

```
browser ──https──> CloudFront (starbour.selpha.com)
                    ├─ /          S3: the page (web/site, plain HTML/CSS/JS, no build step)
                    └─ /api/*     HTTP API ── JWT check (Cognito) ──> Lambda starbour-web-api
                                                                      ├─ the real starbour Engine (bus off)
                                                                      ├─ S3: saves/<player>.json.gz
                                                                      └─ DynamoDB: play time per player per month
sign-in:  browser ──> Cognito (email + password) or Cognito ──> Google
```

One request is one step of the game. The Lambda loads the player's save (the C6 document the
desktop game writes), builds `starbour.engine.server.Engine` with `bus=False` (the headless mode
the gates use, D-55), hands it what T1 would have sent, keeps what it would have published, saves,
and answers with what the page draws. D-169 in `docs/DECISIONS.md` records this.

| Piece | File | What it does |
|---|---|---|
| Game step | `api/starbour_web/game.py` | T1's `handle_line` for the web: parse, T1's own answers (help, status, fleet, shields), the same confirmations (end with a hazard countdown or a battle and no fire order, fire that starts a fight, new), everything else through `Engine.handle` |
| What the page draws | `api/starbour_web/viewmodel.py` | The sector, galaxy and universe grids as cell kinds (T2's rules, cell for cell); T4's status column exported from Rich to HTML; the HUD numbers; ships and planets nearby; T1's completion words. The snapshot never leaves the server, so fog of war holds |
| Play time | `api/starbour_web/quota.py` | The rules below, and the DynamoDB counter |
| Saves | `api/starbour_web/store.py` | One gzipped save per player in S3 |
| API | `api/starbour_web/handler.py` | `GET /api/me`, `POST /api/ping`, `POST /api/game` (load, new, command) |
| Page | `site/` | `index.html`, `style.css`, `auth.js` (sign-in), `chart.js` (the star chart), `app.js` (everything else), `privacy.html` (the privacy policy Google needs before the sign-in can be published) |
| Command deck | `site/deck.js`, `site/deckui.js` | Pick a command, fill in only what it needs, see the exact line it sends. `deck.js` holds each command's rules with no page code (when it applies, defaults, costs and ranges, the line it builds); `deckui.js` draws it. The server's `viewmodel.deck()` supplies prices, upgrade amounts, warp reach, weapon ranges and standing peace offers from the engine's own formulas, and `viewmodel.suggestions()` the one-tap chips |
| AWS | `infra/template.yaml` | One CloudFormation stack, `starbour-web`, in London (eu-west-2) |
| Deploys | `../.github/workflows/web.yml` | Tests, then uploads the Lambda code and the page with a one-hour credential (no stored key) |
| Local copy | `dev_server.py` | The whole game on your computer, no AWS |

### Play time

* The page pings once a minute while its tab is visible and the player has used the keyboard,
  mouse or screen in the last 5 minutes. Every game request counts as a ping too.
* Each ping adds the time since the previous one, at most 90 seconds; the first ping after a
  break adds nothing. A hidden tab, an idle player or a closed browser stops the clock.
* 5 hours a calendar month in UTC, starting again at 00:00 UTC on the 1st. When it is used up,
  `new` and commands are refused with a message saying when it resets; the game stays saved.
* Unlimited for the addresses in the SSM parameter `/starbour-web/owner-emails`.
* Signing in with Google and with a password on the same address reaches the same game and the
  same allowance (both are keyed by the address, as on ML Professor).

### What it costs

Nothing here runs or bills by the hour. At hobby scale every part sits in a free tier or costs
pennies: Lambda (per request, arm64, capped at 10 at once), the HTTP API (about $1 per million
requests), DynamoDB on demand, S3 storage of a few kB per player, CloudFront, Cognito Lite (free
for the first 10,000 monthly users). The `selpha.com` hosted zone already exists. The API is
throttled to 10 requests a second (bursts of 20).

## Check it yourself

From the repository root, with Python 3.12:

```
python -m pip install -e . pytest pytest-timeout
python -m pytest web/api/tests -q          # 43 tests (some need node)
python web/dev_server.py                   # then open http://127.0.0.1:8765, any email and password
```

`test_offers.py` keeps the page honest (D-171, D-174): every planet stays on the chart whoever is on it, the
course drawn is the course sailed, every button, suggestion and picker default is an order the engine accepts
at that moment, and the prices, proceeds, levels and answers a picker shows are the ones the turn produces.

The other tests include: every command line the deck can build, across four game states (new, docked with cargo,
in battle, offer standing), parses with the game's own parser and is not refused by the engine for its form; one request at a time gives the byte-identical snapshot the engine gives when
run in one go (D-67); the sector grid matches `render_grid` cell for cell, with AI ships, a
battle and the target marker; the page's data never carries the snapshot; the allowance, the
owner's exemption, the month boundary, and refusal when time runs out.

On AWS (needs credentials for account 713825413601):

```
aws cloudformation describe-stacks --stack-name starbour-web --region eu-west-2 --query "Stacks[0].Outputs"
curl -s -o /dev/null -w "%{http_code}\n" https://starbour.selpha.com/api/me     # 401: the API refuses anyone not signed in
```

## Setting it up (done once)

1. An ACM certificate for `starbour.selpha.com` in us-east-1, validated by DNS in the `selpha.com` zone.
2. The stack: `aws cloudformation create-stack --stack-name starbour-web --region eu-west-2 --template-body file://web/infra/template.yaml --capabilities CAPABILITY_NAMED_IAM --parameters ...`
   (the Google client id and secret are the ones the ML Professor pool already uses).
3. In Google Cloud Console, on that OAuth client, add the authorised redirect URI
   `https://starbour-selpha.auth.eu-west-2.amazoncognito.com/oauth2/idpresponse`. Until then the
   Google button fails with `redirect_uri_mismatch`; email sign-in works without it.
4. Push to `main` (or `web-game`): the workflow builds and deploys.
