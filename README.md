# Fog Mode

**Two trains, one connection, one email — only when it matters.**

Fog Mode watches a two-train journey on Indian Railways during fog season. You enter your two trains once. It stays quiet while your connection is safe, and emails you once — with the reason and the next trains home — only when the evidence says your connection is really at risk.

> 🚧 **Work in progress.** Built for [AWS Winter Hacks](https://www.wemakedevs.org/aws/winter) (WeMakeDevs × AWS Builder Center), 17–20 December 2026. This README describes the design; sections marked *planned* are not built yet.

---

## Contents

- [The problem](#the-problem)
- [What Fog Mode does](#what-fog-mode-does)
- [The hard part: when to alert](#the-hard-part-when-to-alert)
- [Architecture on AWS](#architecture-on-aws)
- [Train data: live, cached and replayed](#train-data-live-cached-and-replayed)
- [Repository layout](#repository-layout-planned)
- [Getting started](#getting-started-planned)
- [Scope and honest limits](#scope-and-honest-limits)
- [Credits and disclaimer](#credits-and-disclaimer)

---

## The problem

Every winter, fog turns a two-train trip home into a gamble.

- Railway zones have cancelled or cut back dozens of trains for fog from **1 December 2026 to 28 February 2027** ([Business Today](https://www.businesstoday.in/latest/trends/photo/fog-season-train-cancellations-which-trains-wont-run-till-february-28-and-on-which-days-572007-2026-12-09)).
- Last winter, foggy mornings left trains on the Delhi–Punjab mainline **2–6 hours late** ([Goodreturns](https://www.goodreturns.in/news/north-india-train-delays-fog-disrupts-vande-bharat-services-011-1481274.html)).

A student going home for the break — say Delhi → Kanpur, then Kanpur → Gorakhpur — has no good way to know whether the first train's delay will cost them the second. Checking a live-status app every ten minutes is tiring, and the data is often stale or jumpy.

## What Fog Mode does

One setup screen, one trip card, and an email only when you need to act.

1. **Enter the trip.** Train 1's number and date, then train 2's number. Fog Mode finds the junction as the station both routes share, and asks only if there are several.
2. **Pick a transfer pace.** Travelling light, heavy luggage, or with an elderly relative or small child. This sets the minutes you need to change platforms.
3. **Subscribe.** Enter an email and confirm it from your inbox (one click).
4. **Watch the trip card.** Status, the connection margin with a ± range, and how old the data is: *"last report 18 min ago, near Aligarh"*.
5. **Get one useful email.** When the status turns **At risk** or **Likely missed**, the email gives the reason and the next 2–3 trains from the junction, each with its own live delay.

An alert reads like this:

> **Your Kanpur connection is at risk.** Train 1 was 95 min late at Aligarh 12 min ago and lost 20 min in the last hour. Train 2 leaves Kanpur at 23:40 and is on time so far. You need about 20 min to change platforms. Margin: −15 min (±25). We will write again only if this changes. Next trains to Gorakhpur: 00:55 (running 30 min late), 02:10 (on time). Check your ticket rules before switching.

```mermaid
flowchart LR
    A["Enter train 1 + date<br/>and train 2"] --> B["Junction found<br/>automatically"]
    B --> C["Pick transfer pace"]
    C --> D["Confirm email"]
    D --> E["Trip card updates<br/>silently"]
    E -->|"evidence says act"| F["One email:<br/>reason + next trains"]
```

---

## The hard part: when to alert

Live train data in India is crowdsourced and patchy. A naive app either spams you on every jump in the feed or goes silent when the data stops. Fog Mode reduces each trip to **one number — the connection margin** — widens its ± range as the data ages, and emails only when the state moves up **and two fresh reports agree**.

The whole engine is one pure function, `assess(trip, reports, now)`, so it can be unit-tested and replayed at any speed.

### The margin

```math
\text{margin} = (\text{dep}_2 + d_2) - (\text{arr}_1 + \hat{d}_1) - T_{\text{transfer}}
```

| Term | Meaning |
|---|---|
| $\text{dep}_2$, $\text{arr}_1$ | Scheduled departure of train 2 and arrival of train 1 at the junction |
| $\hat{d}_1$ | **Train 1's projected delay:** latest delay plus the last hour's growth rate × hours left, capped at +60 min. In fog, delays tend to grow along the route. |
| $d_2$ | **Train 2's delay:** its live delay if it passes through the junction, or the station board if it starts there. In fog the second train is often late too — which can save the connection. |
| $T_{\text{transfer}}$ | Station base time (15 / 20 / 30 min for normal / big / very large junctions) × pace (light 1.0, heavy luggage 1.3, elderly or child 1.6) |

**The ± range** starts at 10 min, plus 0.3 min for every minute since the last report, plus 5 min for every hour train 1 has left. These are starting values, tuned on recorded runs.

### Connection states

Two states are silent on purpose: the trip card updates, the inbox does not.

```mermaid
stateDiagram-v2
    direction TB
    OnTrack: On track
    OnTrack: margin − range ≥ 0 · silent · check every 20 min
    Watching: Watching
    Watching: margin ≥ 0, range crosses 0 · silent · check every 10 min
    AtRisk: At risk ✉
    AtRisk: margin < 0, could still make it · email 1 — reason + next trains
    Missed: Likely missed ✉
    Missed: margin + range < 0 · email 2 — take the next train

    [*] --> OnTrack
    OnTrack --> Watching: range crosses zero (silent)
    Watching --> AtRisk: 2 fresh reports agree
    AtRisk --> Missed: 2 fresh reports agree
    AtRisk --> OnTrack: margin ≥ +10 on 2 fresh reports · one calm email
    Missed --> OnTrack: margin ≥ +10 on 2 fresh reports · one calm email
```

### Evidence rules

| Rule | Why |
|---|---|
| A report is **fresh** if under 30 min old. Stale data freezes every transition, and the card shows its age. | Patchy crowdsourced data must never cause a false alarm or a false all-clear. |
| Moving up to *At risk* or *Likely missed* needs **2 fresh reports in a row that agree**. | Ignores one-off jumps in the feed. |
| Within 60 min of train 2's departure, **1 fresh report is enough**. | Waiting for a second would leave no time to act. |
| *Back on track* needs **+10 min or more on 2 fresh reports**. | Stops flip-flopping between *At risk* and *On track*. |
| Never send the same state twice; **at most 3 emails a trip**. | Keeps the inbox calm. |

**Checking cadence:** every 20 min while *On track*, every 10 min when *Watching* or within 90 min of the change. Train 2 is checked only in the last 2 hours. A 6-hour trip uses about 35 API requests.

---

## Architecture on AWS

Four AWS services do all the work, deployed with **AWS SAM CLI** in **ap-south-1 (Mumbai)**. The API Lambda also serves the web page, so the stack stays at four services.

```mermaid
flowchart LR
    subgraph Client
        P["📱 Phone browser<br/>sets up a trip,<br/>shows the trip card"]
        M["📧 Email inbox<br/>at most 3 emails a trip"]
    end

    subgraph AWS["AWS · ap-south-1"]
        API["API Lambda<br/>Function URL<br/>page + trips + subscribe"]
        SCH["EventBridge Scheduler<br/>one-time schedule per trip,<br/>deleted after it runs"]
        POL["Poller Lambda<br/>risk engine:<br/>margin + evidence rules"]
        DDB[("DynamoDB<br/>trips, reports, state,<br/>alerts, cached responses")]
        SNS["SNS topic<br/>email, filtered by trip"]
    end

    FEED["🚆 Train feed<br/>RailRadar API (live)<br/>recorded run (replay)"]

    P -- "create trip" --> API
    API -- "save trip" --> DDB
    API -- "subscribe email" --> SNS
    API -- "first check" --> SCH
    SCH -- "wakes on time" --> POL
    POL -- "fetch (cached)" --> FEED
    POL -- "reports + state" --> DDB
    POL -- "sets next check" --> SCH
    POL -- "on a state change" --> SNS
    SNS -- "email" --> M
    P -- "poll trip card" --> API
```

**The core design is the loop between the poller and the scheduler:** each run decides when the next check happens — further apart while the trip is safe, closer together near the change. Nothing runs in between.

### One check, step by step

```mermaid
sequenceDiagram
    autonumber
    participant S as EventBridge Scheduler
    participant L as Poller Lambda
    participant D as DynamoDB
    participant F as Train feed
    participant N as SNS

    S->>L: invoke(tripId)
    L->>D: load trip, recent reports, current state
    L->>D: look up cached feed response
    alt cache miss or expired
        L->>F: GET /v1/trains/{number}/live
        F-->>L: delay, location, lastUpdatedAt
        L->>D: store response (TTL 5 min)
    end
    L->>D: append timestamped report
    L->>L: assess(trip, reports, now) → state, margin, range
    opt state moved and evidence rules pass
        L->>N: publish(tripId, reason, next trains)
        L->>D: record alert sent
    end
    L->>S: create next one-time schedule (10 or 20 min)
```

### Services

| Service | Job in Fog Mode | Why it fits |
|---|---|---|
| **EventBridge Scheduler** | A one-time schedule per trip; each run sets the next one, closer together near the change | Exact timing per trip with nothing running in between; schedules delete themselves after they run |
| **Lambda** | The API (Function URL, which also serves the page) and the poller with the risk engine | Runs only when a trip needs checking |
| **DynamoDB** | Trips, timestamped reports, state, emails sent, cached feed responses | One table keyed by trip; TTL expires the cache |
| **SNS** | One topic, email subscriptions filtered on trip ID | Email works anywhere in India without DLT registration |

### Data model (single table)

| PK | SK | Attributes |
|---|---|---|
| `TRIP#<id>` | `META` | train numbers, junction, pace, email, state |
| `TRIP#<id>` | `OBS#<time>#<leg>` | delay, station, report age |
| `TRIP#<id>` | `ALERT#<time>` | state sent, margin, range |
| `CACHE#<key>` | — | trimmed feed response, `ttl` attribute |

---

## Train data: live, cached and replayed

Indian Railways has no open live-data API. Fog Mode uses the **[RailRadar API](https://railradar.in/docs)**, an independent service whose live positions come from anonymized GPS shared by its users on board — patchy by nature, which is exactly the problem Fog Mode is built to handle.

| Endpoint | Used for |
|---|---|
| `GET /v1/trains/{number}/live` | Current position, delay, ETA and `lastUpdatedAt` for each leg |
| `GET /v1/trains/{number}` | Schedule: stops and times, to find the junction |
| `GET /v1/trains/between/{from}/{to}` | Next trains from the junction home |
| `GET /v1/stations/{code}/live` | Junction arrivals and departures, with platform numbers |
| `POST /v1/journeys/overlay` | Delay history per leg: how much time a train usually loses |

**Request budget.** The free plan allows 500 requests a month (30/min, non-commercial). Every response is cached in DynamoDB — 5 minutes for live status, 24 hours for schedules — and development runs against saved test fixtures, not the live API.

### One feed interface, two implementations

```mermaid
flowchart LR
    ENG["Risk engine<br/>assess(trip, reports, now)"]
    IF{{"Feed interface"}}
    LIVE["LiveFeed<br/>calls RailRadar<br/>real clock"]
    REP["ReplayFeed<br/>plays a recorded run<br/>compressed clock: 6 h → 90 s"]
    ENG --> IF
    IF --> LIVE
    IF --> REP
```

The engine takes `now` as an input, so replay only moves the clock. The page always shows a banner — **LIVE** or **REPLAY of a recorded run** — and simulated traces are labelled **SIMULATED**.

**Data terms.** RailRadar allows showing its data in your own app but not redistributing it in bulk. This repo commits only the fields replay needs (time, station, delay), never raw response dumps.

---

## Repository layout

Python 3.12+, standard library only — nothing to install to run it.

```
fog-mode/
├── src/fogmode/
│   ├── models.py      # Trip, Report, Assessment and the four states
│   ├── engine.py      # assess(trip, reports, now): the risk engine, pure
│   ├── feed.py        # LiveFeed (RailRadar), ReplayFeed, junction finder
│   ├── tracker.py     # run_check(): one check, shared by AWS and replay
│   └── messages.py    # trip card line and alert emails
├── scripts/
│   ├── replay.py      # play a recorded trip through the engine, fast
│   └── record.py      # record live delays overnight for replay
├── recordings/        # trimmed runs for replay (time, station, delay only)
└── tests/             # engine scenarios, feed parsing, whole-trip replays
```

*Planned next:* `template.yaml` (SAM), the API and poller Lambda handlers, and the web page.

## Getting started

```bash
# run the tests
python3 -m pytest

# watch a whole trip play out (6 hours in 90 seconds; add --instant for no waiting)
python3 scripts/replay.py recordings/simulated-delhi-kanpur-gorakhpur.json

# record real trains overnight (free RailRadar key in the git-ignored .env file)
echo "RAILRADAR_API_KEY=rg_..." > .env
python3 scripts/record.py 12556 12560 19725 --every 15 --max-requests 200
```

**Recording in the cloud.** [`.github/workflows/record.yml`](.github/workflows/record.yml) runs the recorder every 15 minutes on GitHub Actions, so it keeps going with the laptop off. Readings (time, station, delay only) go to the `recordings` branch. It needs the key as a repo secret: `gh secret set -f .env`.

*Planned:* deploying to AWS with the [SAM CLI](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/install-sam-cli.html) in `ap-south-1`.

---

## Scope and honest limits

**In scope:** two-leg Indian Railways trips, email alerts, next-train suggestions, live and replay modes, a phone-friendly web page.

**Out of scope:** booking or changing tickets, refunds, SMS (needs DLT registration in India), more than two legs, a native app.

**Limits:**

- Live data is **crowdsourced** and can be missing or late; Fog Mode shows the data's age and refuses to change state on stale data.
- The demo video plays a **recorded real run**, clearly labelled as a replay.
- Alerts go by **email**, not SMS.
- Fog Mode is **not affiliated with Indian Railways**, CRIS or IRCTC. Always check NTES or call 139 before acting on an alert.

## Credits and disclaimer

- Train data: **[RailRadar](https://railradar.in)**. Fog Mode is an independent project and is not affiliated with RailRadar or Indian Railways.
- Built for **AWS Winter Hacks** by WeMakeDevs × AWS Builder Center.
- **AI coding tools used:** Claude Code (Anthropic) — used to draft this README and diagrams. The full list will be kept up to date here and in the hackathon writeup.

## Team

*To be added.*
