# Fog Mode

**Two trains, one connection, one email, and only when it matters.**

Fog Mode watches a two-train journey on Indian Railways during fog season. You enter your two trains once. It stays quiet while your connection is safe. It emails you only when the evidence says the connection is really at risk, and it tells you what to do and which later trains still work.

**Try it:** https://sunnykumar28.github.io/fog-mode/ (press **Try a sample trip** to see an alert arrive in about 5 minutes).

**Watch the demo:** [Fog Mode demo video](https://drive.google.com/file/d/11VLOUyJEgJJVjoKMmGjrzDBMf_BKNpXU/view?usp=sharing): a walkthrough of how the app looks, how it works and what it does.

---

## Contents

- [The problem](#the-problem)
- [What Fog Mode does](#what-fog-mode-does)
- [A real foggy night](#a-real-foggy-night)
- [The hard part: when to alert](#the-hard-part-when-to-alert)
- [Architecture on AWS](#architecture-on-aws)
- [Train data: live, cached and replayed](#train-data-live-cached-and-replayed)
- [Abuse and cost limits](#abuse-and-cost-limits)
- [Repository layout](#repository-layout)
- [Getting started](#getting-started)
- [Scope and honest limits](#scope-and-honest-limits)
- [Credits and disclaimer](#credits-and-disclaimer)

---

## The problem

Every winter, fog turns a two-train trip home into a gamble.

- Railway zones have cancelled or cut back dozens of trains for fog from **1 December 2026 to 28 February 2027** ([Business Today](https://www.businesstoday.in/latest/trends/photo/fog-season-train-cancellations-which-trains-wont-run-till-february-28-and-on-which-days-572007-2026-12-09)).
- Last winter, foggy mornings left trains on the Delhi–Punjab mainline **2–6 hours late** ([Goodreturns](https://www.goodreturns.in/news/north-india-train-delays-fog-disrupts-vande-bharat-services-011-1481274.html)).

A student going home for the break, say New Delhi → Kanpur on one train and Kanpur → Darbhanga on the next, has no good way to know whether the first train's delay will cost them the second. Checking a live-status app every ten minutes through the night is tiring, and the data is often stale or jumpy.

## What Fog Mode does

One setup screen on your phone, one status page, and an email only when you need to act.

1. **Enter train 1's number.** Fog Mode shows its name, so you know you typed it right, and lists where you can board.
2. **Pick your boarding station and the date on your ticket.** Fog Mode works out which day's run of the train that is.
3. **Enter train 2's number and pick where you change.** Only stations where both trains stop are offered.
4. **Pick a pace:** travelling light, with luggage, or with an elderly relative or small child. This sets the minutes you need to change platforms.
5. **Enter an email and confirm it.** One click in the email from *Fog Mode (no-reply@sns.amazonaws.com)*. Nothing runs until you do.
6. **Check the status page whenever you like.** It shows the state, the expected times, how sure we are, and how old the data is. You never have to check it.
7. **Get at most 3 emails.** *At risk*, *Likely missed*, or *Back on track*, each with clock times, plain advice and the later trains that still work. If the data goes silent close to your change, you get one *We've lost track* email instead of false comfort.

Every email is plain template text, not AI-written: the same facts always produce the same words. This is a real one, from the replay of the night described below:

> **At risk: you may miss 19725 at Kanpur Central (leaves 07:30 Fri)**
>
> Your change at Kanpur Central is at risk. Don't cancel anything yet.
>
> - 12556 is expected at Kanpur Central around 07:15 (due 03:00, about 4 h 15 min late).
> - 19725 is due to leave Kanpur Central at 07:30 Fri. We start checking it at 05:30.
> - With about 26 min to change platforms, you'd be about 11 min short, but this can move about 34 min either way, so you may still make it.
> - Last report from 12556: 5 min ago, near Chola, 3 h 15 min late.
>
> If you miss it, later trains to Darbhanga (seats not checked):
> - 08:05 19623 Madar - Darbhanga Amrit Bharat: works if 12556 is in by 07:39
> - 18:00 02570 Darbhanga Clone Special: works if 12556 is in by 17:34
> - 18:15 12566 Bihar Sampark Kranti: works if 12556 is in by 17:49
>
> Your 19725 ticket is for that train only. Confirm on NTES or call 139 before you change plans.

```mermaid
flowchart LR
    A["Train 1 number<br/>→ boarding station + date"] --> B["Train 2 number<br/>→ change station"]
    B --> C["Pick pace"]
    C --> D["Confirm email"]
    D --> E["Status page updates<br/>silently"]
    E -->|"evidence says act"| F["Email: what's happening,<br/>what to do, later trains"]
```

## A real foggy night

On the night of 17–18 December 2026 we recorded two real trains every 15 minutes (152 readings):

- **12556 Gorakhdham SF Express**, New Delhi 21:25, due at Kanpur Central 03:00. It reached Kanpur at about 06:58, **238 minutes late**.
- **19725**, due to leave Kanpur Central for Darbhanga at 07:30. It ran **about an hour late** itself.

The connection was made, because the second train was late too. Played through Fog Mode, the night produces exactly **two emails**:

- **01:40 *At risk*:** two fresh reports agreed that 12556 had fallen far behind.
- **02:30 *Back on track*:** fresh reports showed enough margin again.

On the way, the GPS feed several times reported delays 100+ minutes off for a single reading. Fog Mode ignored every one. The recording is in [`src/fogmode/recordings/`](src/fogmode/recordings/), and the web page can replay it 20× faster: the first email arrives about 5 minutes after you confirm.

---

## The hard part: when to alert

Live train data in India is crowdsourced and patchy. A naive app either spams you on every jump in the feed or goes silent when the data stops. Fog Mode reduces each trip to **one number, the connection margin**, widens its ± range as the data ages, and emails only when the state moves up **and the evidence agrees**.

The whole engine is one pure function, `assess(trip, reports, now)` in [`engine.py`](src/fogmode/engine.py), so it is unit-tested and replays at any speed.

### The margin

```math
\text{margin} = (\text{dep}_2 + d_2) - (\text{arr}_1 + \hat{d}_1) - T_{\text{transfer}}
```

| Term | Meaning |
|---|---|
| $\text{dep}_2$, $\text{arr}_1$ | Scheduled departure of train 2 and arrival of train 1 at the junction |
| $\hat{d}_1$ | **Train 1's projected delay:** its latest delay plus the last hour's growth rate × time left, capped at +60 min. In fog, delays tend to grow along the route. We never assume a train makes up time. |
| $d_2$ | **Train 2's delay**, checked from 2 hours before it leaves. In fog the second train is often late too, which can save the connection. |
| $T_{\text{transfer}}$ | Station base time (20 min for big junctions, 30 for very large ones) × pace (light 1.0, luggage 1.3, elderly or child 1.6) |

**The ± range** starts at 10 min, plus 0.3 min for every minute since the last report, plus 5 min for every hour train 1 still has to run.

### Connection states

Two states are silent on purpose: the status page updates, the inbox does not.

```mermaid
stateDiagram-v2
    direction TB
    OnTrack: On track
    OnTrack: margin − range ≥ 0 · silent · check every 20 min
    Watching: Watching
    Watching: margin ≥ 0, range crosses 0 · silent · check every 10 min
    AtRisk: At risk ✉
    AtRisk: margin < 0, could still make it
    Missed: Likely missed ✉
    Missed: margin + range < 0

    [*] --> OnTrack
    OnTrack --> Watching: range crosses zero (silent)
    Watching --> AtRisk: train 1's fresh reports agree
    AtRisk --> Missed: train 1's fresh reports agree
    AtRisk --> OnTrack: margin ≥ +10 on fresh reports ✉
    Missed --> OnTrack: margin ≥ +10 on fresh reports ✉
```

### Evidence rules

| Rule | Why |
|---|---|
| A report is **fresh** if under 30 min old. Stale data freezes every transition, and the page shows its age. | Patchy data must never cause a false alarm or a false all-clear. |
| A delay that jumps **20+ min up or down within 30 min** is held until the next report agrees. | Crowdsourced GPS sometimes reports a delay hours off, as it did on the recorded night. |
| Raising an alert needs **2 fresh reports from train 1 that agree**. Train 2 reporting again doesn't count. | Ignores one-off jumps in the feed. |
| Within 60 min of train 2 leaving, **1 fresh report is enough**. | Waiting for a second would leave no time to act. |
| *Back on track* needs **+10 min or more** on fresh reports. | Stops flip-flopping between *At risk* and *On track*. |
| Once train 1 reports **at the junction or beyond**, its later reports are ignored. | It runs on after your change; its later delay is not yours. |
| Never the same email twice in a row; an alert can come again only after a *Back on track*; **at most 3 emails a trip**. | Keeps the inbox calm, and never leaves "safe again" as the last word when it isn't. |
| If the data goes silent within 90 min of the change while the trip isn't safe, send **one** *We've lost track* email. | Silence must not look like "all fine". |

**Checking cadence:** every 20 min while *On track*, every 10 min when *Watching* or within 90 min of the change. Live trips start 30 min before boarding. Train 1 is no longer fetched once it reaches the junction, and train 2 is fetched only in its last 2 hours.

---

## Architecture on AWS

Five AWS services do the work, deployed with **AWS SAM** in **ap-south-1 (Mumbai)** from [`template.yaml`](template.yaml). The API Lambda also serves the page. The RailRadar key lives in SSM Parameter Store as a SecureString and never in code.

```mermaid
flowchart LR
    subgraph Client
        P["📱 Phone browser<br/>sets up a trip,<br/>shows the status page"]
        M["📧 Email inbox<br/>at most 3 emails a trip"]
    end

    subgraph AWS["AWS · ap-south-1"]
        HTTP["API Gateway<br/>HTTP API, throttled"]
        API["API Lambda<br/>page + /api/*"]
        SCH["EventBridge Scheduler<br/>one-time schedule,<br/>deleted after it runs"]
        POL["Check Lambda<br/>risk engine"]
        DDB[("DynamoDB<br/>trips, cached timetables,<br/>live slots, rate limits")]
        SNS["SNS<br/>one topic per trip,<br/>deleted when it ends"]
        SSM["SSM Parameter Store<br/>RailRadar key"]
    end

    FEED["🚆 RailRadar API (live)<br/>or a recorded night (replay)"]

    P --> HTTP --> API
    API -- "save trip" --> DDB
    API -- "topic + email subscription" --> SNS
    API -- "first check in 1 min" --> SCH
    SCH -- "wakes on time" --> POL
    POL -- "fetch" --> FEED
    POL -- "reports + state" --> DDB
    POL -- "next check: 10 or 20 min" --> SCH
    POL -- "on a state change" --> SNS
    SNS -- "email" --> M
    POL -.-> SSM
    API -.-> SSM
```

**The core design is the loop between the check and the scheduler.** Each check decides when the next one happens: further apart while the trip is safe, closer together near the change. Nothing runs in between, and nothing runs at all when no trip is active.

### One check, step by step

```mermaid
sequenceDiagram
    autonumber
    participant S as EventBridge Scheduler
    participant L as Check Lambda
    participant D as DynamoDB
    participant F as RailRadar
    participant N as SNS (trip topic)

    S->>L: invoke(trip_id)
    L->>D: load the trip
    alt email not confirmed yet
        L->>S: look again in 1 min (no train data spent)
    else live trip, more than 30 min before boarding
        L->>S: wake 30 min before boarding
    else
        L->>F: GET /v1/trains/{number}/live?date=run
        L->>L: assess(trip, reports, now)
        opt state moved and evidence rules pass
            L->>N: publish the email
        end
        L->>S: next one-time schedule (10 or 20 min)
    end
    L->>D: save the trip
```

If a check fails (RailRadar down, a timeout), it books a retry in 5 minutes instead of ending the chain. If an email fails to send, the next check decides again. A trip whose email is never confirmed ends after an hour.

### Services

| Service | Job in Fog Mode | Why it fits |
|---|---|---|
| **EventBridge Scheduler** | One-time `at()` schedule per check; each check books the next | Exact timing per trip, nothing idle; schedules delete themselves |
| **Lambda** (2 functions) | The API and page; the check with the risk engine | Runs only when someone uses the page or a trip needs checking |
| **DynamoDB** | One JSON document per trip; cached timetables; live-trip slots; rate-limit counters | One table, on-demand; counters expire by TTL |
| **SNS** | One topic per trip with one email subscription, deleted when the trip ends | Email works anywhere in India without DLT registration; no shared topic, so one trip can never affect another's email |
| **API Gateway** (HTTP API) | Public page and API, throttled to 5 requests/s | Cheap and simple |

The email address is given to SNS only and is not stored in DynamoDB. Rate limits count a hash of it.

---

## Train data: live, cached and replayed

Indian Railways has no open live-data API. Fog Mode uses the **[RailRadar API](https://railradar.in/docs)**, an independent service whose live positions come from GPS shared by passengers on board. That data is patchy by nature, which is exactly the problem Fog Mode is built to handle.

| Endpoint | Used for | Cached |
|---|---|---|
| `GET /v1/trains/{number}` | Stops, times and run days, for setup | 7 days (unknown numbers: 1 day) |
| `GET /v1/trains/between/{from}/{to}` | Later trains from the junction, for the alert email | 7 days |
| `GET /v1/trains/{number}/live?date=` | The delay and position of that day's run | Not cached: each check needs it fresh |

### One feed interface, two implementations

```mermaid
flowchart LR
    ENG["Risk engine<br/>assess(trip, reports, now)"]
    IF{{"Feed interface"}}
    LIVE["LiveFeed<br/>calls RailRadar<br/>real clock"]
    REP["ReplayFeed<br/>plays a recorded night<br/>clock 20× faster"]
    ENG --> IF
    IF --> LIVE
    IF --> REP
```

The engine takes `now` as an input, so replay only moves the clock. The same check code runs in both modes, and the page always shows a **LIVE** or **REPLAY** banner. Replay emails carry a `[RECORDED 17-18 Dec 2026]` prefix.

**Data terms.** RailRadar allows showing its data in your own app but not redistributing it in bulk. This repo commits only the fields replay and tests need (time, station, delay; trimmed timetables), never raw response dumps.

## Abuse and cost limits

The page is public and the RailRadar plan is free (500 calls a month), so every limit is enforced on the server:

- **3 live trips at once**, using slots that are taken atomically in DynamoDB and freed when a trip ends.
- **3 trips per email address per day**, and **20 replay demos per hour** in total.
- **A 30-day RailRadar budget** (200 calls by default, the `RailRadarBudget` parameter). Each call is counted first, and once the budget is spent Fog Mode stops calling.
- **Live trips only within 2 days of boarding**, starting 30 minutes before it. No data is spent before the email is confirmed.
- **The HTTP API is throttled** to 5 requests/s with bursts of 10.

---

## Repository layout

Python 3.13, standard library only at runtime (`boto3` comes with Lambda).

```
fog-mode/
├── template.yaml          # SAM: HTTP API, 2 Lambdas, DynamoDB, Scheduler role
├── src/fogmode/
│   ├── models.py          # Trip, Report, Assessment and the four states
│   ├── engine.py          # assess(trip, reports, now): the risk engine, pure
│   ├── setup.py           # train numbers + date + stations -> a Trip
│   ├── feed.py            # LiveFeed (RailRadar) and ReplayFeed
│   ├── tracker.py         # run_check(): one check, shared by AWS and replay
│   ├── messages.py        # status lines and alert emails (plain templates)
│   ├── store.py           # a trip as one JSON document
│   ├── cloud.py           # the Check Lambda and every AWS call
│   ├── api.py             # the API Lambda: page, setup, demo, status
│   ├── web/index.html     # the page: no framework, phone-first
│   └── recordings/        # the recorded night, trimmed
├── scripts/
│   ├── serve.py           # the whole app on localhost, AWS faked in memory
│   ├── replay.py          # play a recording through the engine in the terminal
│   └── record.py          # record live delays for replay
├── recordings/            # raw readings from the recorded night
└── tests/                 # engine scenarios, setup, API, cloud, whole-night replays
```

## Getting started

```bash
# run the tests (pytest, no network, no AWS)
python3 -m pytest

# replay the real night in the terminal
python3 scripts/replay.py src/fogmode/recordings/recorded-delhi-kanpur-darbhanga-2026-12-18.json --instant

# the whole app on http://localhost:8000, with AWS faked in memory (emails print to the terminal)
python3 scripts/serve.py

# record real trains (needs a free RailRadar key in the git-ignored .env file)
python3 scripts/record.py 12556 19725 --every 15 --max-requests 200
```

### Deploy to AWS

Needs the [AWS CLI](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html) and [SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html).

```bash
# 1. store the RailRadar key in Parameter Store (once; never in code)
set -a; . ./.env; set +a
aws ssm put-parameter --name /fogmode/railradar-api-key --type SecureString \
    --value "$RAILRADAR_API_KEY" --region ap-south-1

# 2. build and deploy
sam build
sam deploy --stack-name fog-mode --region ap-south-1 --capabilities CAPABILITY_IAM --resolve-s3
```

The deploy prints `WebsiteUrl`: open it on a phone.

---

## Scope and honest limits

**In scope:** two-train Indian Railways trips, email alerts, later-train suggestions, live and replay modes, a phone-friendly page.

**Out of scope:** booking or changing tickets, refunds, SMS (needs DLT registration in India), more than two trains, a native app.

**Limits:**

- Live data is **crowdsourced** and can be missing or late. Fog Mode shows the data's age and never changes state on stale data.
- **Cancelled trains** are not detected yet. A cancelled train looks like a train with no data.
- Later-train suggestions don't check seats or ticket rules.
- The demo plays a **recorded real night**, clearly labelled as a replay.
- Fog Mode is **not affiliated with Indian Railways**, CRIS, IRCTC or RailRadar. Always check NTES or call 139 before acting on an alert.

## Credits and disclaimer

- Train data: **[RailRadar](https://railradar.in)**. Fog Mode is an independent project.
- Built for **AWS Winter Hacks** by WeMakeDevs × AWS Builder Center.
- **AI coding tools used:** Claude Code (Anthropic), for code, tests, reviews, this README and the diagrams.

## Team

*To be added.*
