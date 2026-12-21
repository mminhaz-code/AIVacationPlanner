# AI Vacation Planner — System Design Document

**Version:** 1.0  
**Date:** December 20, 2026  
**Source Requirements:** [`docs/AIVacationPlanner.md`](./AIVacationPlanner.md)  
**Target Use Case:** Personal, non-commercial, budget-optimized family road-trip planning powered by free OpenRouter LLMs and open-source/free tooling.

---

## 1. Executive Summary & Design Philosophy

Planning a multi-day family road trip on a budget is a **constrained multi-objective optimization problem** balancing **wow factor**, **driving fatigue**, **cost**, **novelty**, **dietary constraints**, and **strict daily time windows**.

While LLMs excel at understanding preferences, synthesizing online reviews into qualitative "wow" ratings, and reasoning about dietary/takeout suitability, they are unreliable at arithmetic, travel-time estimation, and strict time-window scheduling—especially on **OpenRouter's `:free` tier**, which enforces tight rate limits (RPM/RPD) and varies in tool-calling reliability.

Accordingly, this system uses a **Hybrid Neuro-Symbolic Architecture**:

1. **Deterministic Python Engines** handle all routing, distance/duration matrices, reward math, daily time-window bin-packing, date-window comparisons, and cost arithmetic.
2. **OpenRouter `:free` LLM Agents** handle only semantic tasks: parsing natural-language intent, scoring POI "wow" factor and visit duration from scraped/API metadata, evaluating restaurant dietary fit (vegetarian/seafood/halal + takeout), and explaining trade-offs during human review.
3. **File-Based JSON Checkpointing** stores every intermediate stage as human-readable JSON on disk, enabling seamless **Human-in-the-Loop (HITL)** iteration across the three core phases without re-running expensive or rate-limited upstream calls.
4. **Aggressive Local Caching** (SQLite) caches all external API responses and LLM calls so iterative refinements cost zero extra API quota.

---

## 2. High-Level Architecture

```mermaid
flowchart TB
    UI["Streamlit Web UI + Interactive Folium Map / Typer CLI"]
    ORCH["Workflow Orchestrator (LangGraph State Machine)"]
    STATE["JSON Trip Workspace (trips/&lt;trip_id&gt;/*.json)"]
    CACHE["Local SQLite Cache (API + LLM Responses)"]

    subgraph LLM_LAYER["LLM Gateway (OpenRouter :free)"]
        ROUTER["Model Fallback Router + Token-Bucket Rate Limiter + Pydantic Repair"]
    end

    subgraph PHASE1["Phase 1: Intention → Path Proposals"]
        P1A["Intent Parser Agent"]
        P1B["Corridor &amp; POI Discovery Service"]
        P1C["POI Evaluator Agent (Batch Wow Scoring)"]
        P1D["Deterministic Reward &amp; Feasibility Solver"]
    end

    subgraph PHASE2["Phase 2: Path Proposals → Booking Proposals"]
        P2A["Hotel Discovery Service"]
        P2B["Grocery Stop Finder"]
        P2C["Meal-Time Geo-Interpolator &amp; Restaurant Agent"]
        P2D["Date-Window &amp; Cost Optimizer"]
    end

    subgraph PHASE3["Phase 3: Booking Proposals → Daily Schedules"]
        P3A["Deterministic Minute-by-Minute Scheduler"]
        P3B["Itinerary Narrator &amp; Exporter (MD / HTML Map / ICS)"]
    end

    UI <--> ORCH
    ORCH <--> STATE
    ORCH --> PHASE1
    PHASE1 -- "HITL Loop 1 (Edit Weights/POIs)" --> UI
    PHASE1 --> PHASE2
    PHASE2 -- "HITL Loop 2 (Pick Hotels/Dates/Paths)" --> UI
    PHASE2 --> PHASE3
    PHASE3 -- "HITL Loop 3 (Fine-Tune Schedule)" --> UI

    P1A & P1C & P2C & P3B <--> ROUTER
    P1B & P1D & P2A & P2B & P2C & P2D <--> CACHE
```

---

## 3. End-to-End 3-Phase Workflow (Mapping All 10 Steps)

The workflow is modeled as a resumable state machine with **three explicit HITL gates**, directly matching your intended usage pattern:

### Phase 1: Intention → Path Proposals (Steps 1–5)
*Goal: Generate, score, and feasibility-check multiple candidate road-trip loops.*

| Step | Component | Type | Behavior |
| :--- | :--- | :--- | :--- |
| **1. Intent Parsing** | `IntentParserAgent` | LLM + Pydantic | Converts bulleted user intent into a validated `intent.json` (date window, max/preferred days, weekend-day target, origin, mandatory anchors, POI categories, driving limits, dietary rules). |
| **2. Corridor & POI Discovery** | `RouteAndPOIService` | Deterministic (APIs) | Generates **3–5 distinct round-trip loop corridors** connecting origin (`Bothell, WA`) and mandatory anchors (`Rocky Mountain NP`, `Arches NP`) via different outbound/return legs (e.g., northern loop via Yellowstone/Tetons vs. western loop via Boise/Salt Lake vs. southern loop via Moab/Idaho). Queries NPS API, OSM Overpass, and Wikipedia/Wikidata within a configurable buffer (e.g., 25–40 miles) of each corridor. |
| **3. POI Evaluation** | `POIEvaluatorAgent` | LLM (Batched) + APIs | Fetches ratings, review snippets, opening hours, ticket/timed-entry requirements, and entry fees. Prompts the LLM in batches (10–15 POIs per call) to assign a normalized `wow_score` (1–10), `recommended_duration_hrs`, and `novelty_tag`. |
| **4. Path Reward Scoring** | `RewardEngine` | Deterministic | Calculates each candidate loop's reward: `Reward = sum(wow_score * visit_duration_hrs) - (drive_penalty * total_driving_hrs)`. Ranks paths and pauses for **HITL Gate 1a** so you can adjust wow scores, drop places you've already visited, or pin must-sees. |
| **5. Feasibility & Day-Packing** | `FeasibilitySolver` | Deterministic | Packs POIs and driving legs into days respecting hard constraints: standard day `<= 12h` (drive + visit), at most 1–2 stretch days `<= 14h`, hotel arrival `<= 10:00 PM`, daily driving `<= 12h` (prefer `< 9h`), and POI opening hours. Computes an **estimated timestamped trajectory** (where the family is at 8 AM, 1 PM, 7 PM each day). Filters to the **top 50% of feasible high-reward paths**. |

> **HITL Loop 1:** Review ranked feasible loops on an interactive map, tweak individual POI wow scores/durations, toggle POIs on/off, or adjust max daily hours. Only Steps 4–5 re-run (instant, zero LLM calls).

---

### Phase 2: Path Proposals → Booking Proposals & Cost Plan (Steps 6–9)
*Goal: Attach realistic lodging, grocery stops, dietary-compliant takeout restaurants, and total cost across flexible dates.*

| Step | Component | Type | Behavior |
| :--- | :--- | :--- | :--- |
| **6. Hotel Discovery** | `HotelDiscoveryService` | Deterministic + Scraper/API | For each overnight anchor town from Step 5, finds up to **3 candidate hotels** filtered for budget, high review rating (`>= 4.0/5` or `>= 8.0/10`), **free cancellation**, and **free breakfast** (preferred). Captures nightly rate, cancellation policy, breakfast flag, and booking link. |
| **7. Grocery Stop Finder** | `GroceryFinderService` | Deterministic (OSM/Places) | Finds two types of grocery stops: (a) **near each overnight hotel** (supermarkets/bakeries with packaged food, fruit, milk, bakery items), and (b) **on-route large department/supercenter stops** (Walmart Supercenter, Fred Meyer, Target, Costco, Kroger) spaced along long driving legs. |
| **8. Meal-Time Restaurant Discovery** | `RestaurantAgent` | Deterministic + LLM | Uses the **timestamped trajectory from Step 5** to pinpoint the family's expected geographic corridor during each meal window: **Breakfast** (`< 9:00 AM`, skipped if hotel serves breakfast), **Lunch** (`12:30–3:00 PM`), and **Dinner** (`6:00–9:00 PM`). Queries nearby restaurants and uses an LLM batch-filter to pick **up to 3 budget-friendly, well-reviewed, takeout-ready options** matching `vegetarian`, `seafood`, or `halal` criteria—including **phone numbers** for calling ahead to order to-go. |
| **9. Date-Window & Cost Plan** | `CostOptimizer` | Deterministic | Evaluates valid start dates within the flexible window (e.g., August 2026) that maximize **4 weekend days** (e.g., Fri–Sun + next Sat–Sun for a 9–11 day trip to minimize PTO). Computes total trip cost per path: lodging (across candidate dates), park entry fees (automatically checking if an `$80` *America the Beautiful* annual pass beats individual fees), museum tickets, estimated fuel (`total_miles / vehicle_mpg * avg_gas_price`), and food budget. Keeps the **cheapest 50% of surviving paths**. |

> **HITL Loop 2:** Compare surviving paths side-by-side on Reward vs. Total Cost, lock in your preferred date window, swap hotels, or star favorite restaurants. Only affected downstream calculations re-run.

---

### Phase 3: Booking Proposals → Detailed Daily Schedules (Step 10)
*Goal: Produce an execution-ready road-trip itinerary and booking checklist.*

| Step | Component | Type | Behavior |
| :--- | :--- | :--- | :--- |
| **10a. Minute-by-Minute Scheduler** | `ScheduleBuilder` | Deterministic | Generates a conflict-free daily timeline: wake-up time, breakfast (hotel vs. restaurant), departure time, driving legs with rest/grocery stops, POI arrival/departure windows, lunch & dinner takeout call-ahead reminders (30 min before arrival), and hotel check-in (`<= 10:00 PM`). |
| **10b. Ticket & Permit Checker** | `BookingChecklistService` | Deterministic + LLM | Flags time-sensitive reservations—especially **National Park timed-entry permits** (e.g., Rocky Mountain NP and Arches NP require summer timed-entry reservations on Recreation.gov)—with exact booking windows and direct URLs. |
| **10c. Exporter** | `ExportService` | Deterministic | Outputs: (1) `schedule.json`, (2) clean **Markdown / printable PDF road-trip guide**, (3) **Interactive HTML Map** (Folium), (4) **Google Maps daily route deep-links**, and (5) **`.ics` calendar file** with ticket-purchase reminders. |

> **HITL Loop 3:** Request schedule tweaks (e.g., *"Start Day 4 at 7:00 AM to beat Arches heat"* or *"Swap Day 6 dinner to Option #2"*) via UI or natural language; the scheduler re-computes affected timestamps immediately.

---

## 4. JSON State & Data Schema Design

All state between steps lives as human-readable JSON inside a per-trip workspace folder so you can inspect, version-control, or manually edit any step.

### Trip Workspace Layout
```text
trips/
└── 2026-08-rocky-arches/
    ├── 01_intent.json              # Parsed constraints & weights
    ├── 02_corridors_and_pois.json  # Raw candidate loops & discovered POIs
    ├── 03_evaluated_pois.json      # POIs with wow_score, duration, hours, fees
    ├── 04_scored_paths.json        # Ranked loops + user overrides (HITL 1)
    ├── 05_feasible_paths.json      # Day-packed loops with timestamped trajectories
    ├── 06_hotels.json              # Up to 3 hotels per overnight stop
    ├── 07_groceries.json           # Hotel-adjacent & on-route supercenters
    ├── 08_restaurants.json         # Up to 3 veg/seafood/halal takeout spots per meal
    ├── 09_cost_plans.json          # Date-window & total cost comparison (HITL 2)
    ├── 10_daily_schedules.json     # Final minute-by-minute itineraries (HITL 3)
    └── exports/
        ├── itinerary.md
        ├── route_map.html
        └── trip_calendar.ics
```

### Key Schema Examples (Validated with Pydantic v2)

**`01_intent.json`**
```json
{
  "trip_id": "2026-08-rocky-arches",
  "origin": { "name": "Bothell, WA", "lat": 47.7623, "lon": -122.2054 },
  "date_window": {
    "start_earliest": "2026-08-01",
    "end_latest": "2026-08-31",
    "preferred_days": 9,
    "max_days": 11,
    "target_weekend_days": 4
  },
  "mandatory_anchors": ["Rocky Mountain National Park", "Arches National Park"],
  "interests": ["national_park", "state_park", "natural_wonder", "museum", "architecture"],
  "driving_limits": {
    "preferred_daily_hours": 9.0,
    "max_daily_hours": 12.0,
    "standard_active_day_hours": 12.0,
    "stretch_active_day_hours": 14.0,
    "max_stretch_days": 2,
    "latest_hotel_arrival": "22:00"
  },
  "dietary": {
    "allowed_types": ["vegetarian", "seafood", "halal"],
    "prefer_takeout": true,
    "meal_windows": {
      "breakfast_before": "09:00",
      "lunch": ["12:30", "15:00"],
      "dinner": ["18:00", "21:00"]
    }
  },
  "lodging_preferences": {
    "require_free_cancellation": true,
    "prefer_free_breakfast": true,
    "max_options_per_stop": 3
  },
  "scoring_weights": {
    "drive_penalty_per_hour": 1.0,
    "novelty_bonus": 1.2
  },
  "vehicle": { "mpg": 28.0, "est_gas_price_usd": 3.80 }
}
```

**`03_evaluated_pois.json` (single item)**
```json
{
  "poi_id": "nps_arch",
  "name": "Arches National Park",
  "category": "national_park",
  "lat": 38.7331,
  "lon": -109.5925,
  "wow_score": 9.6,
  "wow_rationale": "Iconic red-rock arches (Delicate Arch, Devil's Garden); very high density of viewpoints per hour.",
  "recommended_duration_hrs": 6.0,
  "opening_hours": "24/7 (Timed entry required 07:00-16:00 Apr-Oct)",
  "entry_fee_usd": 30.0,
  "covered_by_nps_pass": true,
  "requires_advance_ticket": true,
  "ticket_url": "https://www.recreation.gov/timed-entry/10088426",
  "user_override": null
}
```

> **Preserving Human Edits:** Every scored object includes a `user_override` field. When you adjust a `wow_score` or `recommended_duration_hrs`, the override is stored separately from the AI estimate so re-running upstream enrichment never clobbers your decisions.

---

## 5. Technology Stack (Free / Open-Source First + Low-Cost Upgrades)

Every component below has a **$0 open-source/free path** that works out of the box, paired with an optional **low-cost upgrade** where spending a few dollars per year meaningfully improves data quality or speed.

| Layer | Free / Open-Source Choice (Default) | Why It Fits | Optional Low-Cost Upgrade |
| :--- | :--- | :--- | :--- |
| **Language & Packaging** | **Python 3.11+** + **`uv`** + **`Pydantic v2`** | Dominant ecosystem for AI agents, geospatial math, and strict JSON validation. | — |
| **Agent Orchestration** | **LangGraph** (MIT) + **OpenAI Python SDK** | Built-in state graph, checkpointing, and `interrupt()` for HITL loops; works cleanly with OpenRouter's OpenAI-compatible API. | — |
| **LLM Provider** | **OpenRouter (`:free` models)** via `https://openrouter.ai/api/v1` | Zero cost; single API for multiple open-weight & free-tier models with fallback routing. | **One-time \$10 OpenRouter credit** (unlocks higher daily free-tier request limits + fallback to ultra-cheap models like Gemini Flash / DeepSeek at ~\$0.01–\$0.05 per full trip). |
| **Routing & Drive Times** | **OpenRouteService (ORS)** free tier (2,000 req/day) or self-hosted **OSRM** (Docker) | Accurate road-network driving times, polylines, and distance matrices (`matrix` endpoint cuts API calls drastically). | **Google Routes API** (includes free monthly credit tier; adds live/typical traffic modeling). |
| **Parks & Landmarks** | **National Park Service (NPS) API** (free) + **OSM Overpass API** (free) + **Wikipedia/Wikidata API** (free) | NPS API gives authoritative park hours, fees, alerts, and reservation rules. OSM + Wikidata cover state parks, museums, and architecture. | **Google Places API (New)** (generous free monthly tier; far better review counts, star ratings, and verified opening hours). |
| **Grocery Stores** | **OSM Overpass API** (free) | Reliable tagging for `shop=supermarket` and brand names (`Walmart`, `Fred Meyer`, `Target`, `Costco`). | **Google Places API (New)** or **Foursquare Places API** (free tier). |
| **Restaurants & Dietary** | **OSM Overpass** (`diet:vegetarian`, `diet:halal`, `cuisine=seafood`, `takeaway=yes`) + **DuckDuckGo (`ddgs`)** + **Crawl4AI** (Apache 2.0) | Zero cost; `Crawl4AI` extracts clean Markdown from restaurant pages/menus for LLM dietary & takeout verification. | **Google Places API** + **Tavily** (1,000 free searches/month) or **Brave Search API** (free tier) for richer review snippets. |
| **Hotel Search & Prices** | **Playwright / Crawl4AI** targeted lookup (Google Hotels / Booking search URLs) + **Amadeus Self-Service** (free test tier) + 1-click pre-filled booking links | Live hotel pricing is the hardest free data source; polite on-demand lookup for only the top 50% paths keeps requests tiny (10–25 lookups/trip). | **SerpApi** (free monthly credits; paid plans or **SearchAPI** / **Apify** pay-as-you-go for clean structured Google Hotels JSON with free-cancellation & breakfast filters). |
| **Optimization / Scheduling** | **Python + Google OR-Tools** (Apache 2.0) + **`shapely`** / **`geopy`** | Deterministic vehicle-routing & time-window constraint solving; fast, exact, and zero LLM tokens. | — |
| **UI & Maps** | **Streamlit** (Apache 2.0) + **Folium / Leaflet** (MIT) + **Typer** (CLI) | Fast interactive HITL tables (editable `st.data_editor` for wow scores!), side-by-side cost/reward charts, and clickable route maps. | — |
| **Caching & Persistence** | **JSON files** (trip state) + **SQLite / `diskcache`** (API & LLM cache) | Zero-setup local files, easy to back up, inspect, and diff in Git. | — |
| **Observability / Debug** | Local structured JSONL logs (prompt, model, latency, tokens, cost) | Full visibility into free-model retries and rate limits without cloud dependencies. | **Langfuse** (free self-hosted Docker or free cloud tier) for visual trace inspection. |

---

## 6. Engineering Around OpenRouter `:free` Tier Constraints

Free OpenRouter models are completely viable for a personal planner **if** the system is designed around their limits:

1. **Configurable Model Fallback Chain (`config.yaml`)**  
   Free models rotate and occasionally hit upstream `429` or `503` errors. The LLM gateway maintains an ordered list of `:free` model IDs (e.g., strong reasoning/JSON models first, fast models second) and automatically rotates on `429`/`5xx` with exponential backoff + jitter.
2. **Token-Bucket Rate Limiter**  
   Throttle outbound LLM requests locally (e.g., max 10–15 RPM) so we rarely trigger OpenRouter's burst limits.
3. **Aggressive Batching (Minimize Request Count)**  
   - Score **10–15 POIs per single LLM call** instead of 1 call per POI.
   - Evaluate **all candidate restaurants for an entire day's meals in 1 call**.
   - Target **< 25 total LLM calls** for a complete end-to-end trip plan.
4. **Strict Structured Outputs + Repair Loop**  
   Every LLM call requests JSON matching a Pydantic schema. If a free model wraps JSON in markdown fences or drops a field, a lightweight deterministic cleaner strips fences first; only on genuine schema failure does it send a short 1-turn repair prompt with the exact Pydantic validation error.
5. **Content-Hashed Disk Cache**  
   Cache `(prompt_hash, schema_version) -> parsed_json` in SQLite. Re-running the pipeline after a code tweak or HITL weight change reuses cached LLM outputs instantly.

---

## 7. Core Algorithms & Optimization Details

### 7.1 Generating Diverse Candidate Loops (Step 2)
A naive routing query from `Bothell, WA -> Rocky Mountain NP -> Arches NP -> Bothell, WA` returns only one path. To generate high-value alternatives:
1. Build a **geographic bounding ellipse** around the origin and mandatory anchors (buffered by ~150 miles).
2. Fetch major "magnet" POIs inside the ellipse (National Parks, National Monuments, top State Parks, major cities with museums/architecture—e.g., Yellowstone, Grand Teton, Craters of the Moon, Dinosaur NM, Salt Lake City, Denver, Glacier).
3. Construct **3–5 distinct loop templates** by pairing different outbound and return intermediate waypoints (avoiding backtracking on the same highway) and querying the routing engine for each loop's polyline and baseline drive time.

### 7.2 Reward Formula & Normalization (Step 4)
Following your specification:
$$\text{Reward}(P) = \sum_{i \in P} \big(\text{wow}_i \times \text{duration}_i \times \text{novelty}_i\big) - \alpha \cdot \text{total\_drive\_hours}(P)$$

- `wow_score`: `1.0–10.0` (derived from normalized review rating, review volume log-scale, and LLM synthesis of uniqueness/scenery).
- `novelty_i`: `1.0` default, configurable (e.g., `0.3` for places the family already visited, `1.2` for brand-new bucket-list sites).
- `alpha` (`drive_penalty_per_hour`): default `1.0` (matches your exact rule), tunable via a slider in the HITL UI.

### 7.3 Deterministic Day-Packing & Meal-Time Geo-Interpolation (Steps 5 & 8)
For each candidate loop, the `FeasibilitySolver` walks the ordered stops from Day 1 (`08:00` departure):
- Tracks `active_hours = driving_hours + visit_hours` and `driving_hours_today`.
- Enforces:
  - `driving_hours_today <= 12.0` (soft penalty above `9.0`).
  - `active_hours <= 12.0` normally; allows up to `14.0` on at most `2` stretch days (`stretch_days_used < 2`).
  - `arrival_at_hotel <= 22:00`.
  - Respects POI opening hours (if arriving after close, shifts visit to next morning and ends day at nearest lodging town).
- **Crucial for Step 8:** As it packs each day, the solver records an interpolated `(timestamp, lat, lon)` polyline trace. To find lunch (`12:30–15:00`) and dinner (`18:00–21:00`) restaurants, Step 8 simply looks up where the car/family is projected to be during those windows and searches within a 5-mile radius of that town or highway exit.

### 7.4 Flexible Date-Window & Cost Optimization (Step 9)
- Generates all candidate `(start_date, end_date)` pairs in August 2026 with duration in `[9, 11]` days.
- Scores each window by **PTO efficiency** (prioritizing windows containing **4 weekend days**, e.g., departing Friday evening or Saturday morning and returning the following Sunday = 9 days using only 5 PTO days).
- Computes total cost per `(path, date_window)`:
  - `Lodging`: sum of median/selected hotel rates for each night (accounting for weekend vs. weekday rate spikes near National Parks).
  - `Park & Museum Fees`: automatically compares `sum(individual_nps_fees)` vs. `$80` (*America the Beautiful* Annual Pass) and picks the cheaper option.
  - `Fuel`: `(total_miles / mpg) * regional_gas_price`.
  - `Food`: estimated grocery + takeout restaurant budget.
- Filters to the **cheapest 50%** of feasible high-reward paths for Step 10.

---

## 8. Proposed Project Structure

```text
C:\w\AIVacationPlanner\
├── docs/
│   ├── AIVacationPlanner.md     # Original requirements
│   └── DESIGN.md                # This design document
├── config/
│   ├── models.yaml              # OpenRouter :free fallback chain & rate limits
│   └── settings.yaml            # API keys (via .env), default scoring weights
├── src/
│   └── vacation_planner/
│       ├── __init__.py
│       ├── cli.py               # Typer CLI entry point
│       ├── ui/
│       │   ├── app.py           # Streamlit HITL web app
│       │   └── map_view.py      # Folium interactive route & stop maps
│       ├── llm/
│       │   ├── client.py        # OpenRouter client + fallback + rate limiter + cache
│       │   └── prompts/         # Versioned prompt templates (Jinja2 / .md)
│       ├── models/              # Pydantic v2 schemas for all 10 JSON stages
│       ├── tools/
│       │   ├── routing.py       # OpenRouteService / OSRM client
│       │   ├── nps.py           # National Park Service API client
│       │   ├── osm.py           # Overpass API (POIs, groceries, restaurants)
│       │   ├── hotels.py        # Hotel search (Playwright/Crawl4AI or SerpApi)
│       │   └── search.py        # DuckDuckGo / Crawl4AI review & menu fetcher
│       ├── engines/
│       │   ├── corridors.py     # Multi-loop candidate generator
│       │   ├── reward.py        # Reward calculation & ranking
│       │   ├── feasibility.py   # Day-packing & meal-time trajectory solver
│       │   ├── cost.py          # Date-window & budget optimizer
│       │   └── scheduler.py     # Step 10 detailed daily itinerary builder
│       ├── agents/
│       │   ├── intent_agent.py
│       │   ├── poi_eval_agent.py
│       │   └── restaurant_agent.py
│       ├── workflow/
│       │   └── graph.py         # LangGraph 3-phase state machine with HITL gates
│       └── exporters/
│           ├── markdown.py      # Printable itinerary guide
│           ├── map_export.py    # Standalone HTML map + Google Maps links
│           └── calendar_ics.py  # .ics file with timed-entry booking reminders
├── trips/                       # Per-trip JSON state & exported itineraries
├── cache/                       # SQLite API & LLM cache (gitignored)
├── tests/                       # Unit tests for reward, feasibility, and cost math
├── .env.example
└── pyproject.toml
```

---

## 9. Phased Implementation Roadmap

To get a working planner quickly and validate it against your **August 2026 Bothell → Rocky Mountain NP & Arches NP** trip:

1. **Milestone 1 — Core Foundation & Phase 1 (Steps 1–5)**
   - Set up `pyproject.toml`, Pydantic schemas, SQLite cache, and the OpenRouter `:free` gateway with fallback + rate limiting.
   - Implement `IntentParserAgent`, ORS/OSRM routing, NPS + OSM POI discovery, batched `POIEvaluatorAgent`, `RewardEngine`, and `FeasibilitySolver`.
   - Deliverable: CLI run that turns your bulleted intent into `05_feasible_paths.json` + an interactive HTML map of candidate loops.
2. **Milestone 2 — Phase 2 Bookings & Cost Plan (Steps 6–9)**
   - Implement `HotelDiscoveryService`, `GroceryFinderService`, meal-time geo-interpolated `RestaurantAgent`, and `CostOptimizer`.
   - Deliverable: `09_cost_plans.json` comparing top paths by Reward vs. Cost across August 2026 weekend-optimized windows.
3. **Milestone 3 — Phase 3 Detailed Schedules & Exporters (Step 10)**
   - Implement `ScheduleBuilder`, timed-entry permit checker, Markdown/PDF guide exporter, Google Maps daily links, and `.ics` calendar export.
4. **Milestone 4 — Streamlit HITL UI & Polish**
   - Build the interactive Streamlit app with editable POI/hotel/restaurant tables, live reward-vs-cost scatter plots, embedded Folium maps, and one-click re-run of downstream steps.

---

## 10. Key Risks & Mitigations

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **OpenRouter `:free` rate limits or model downtime** | Pipeline stalls mid-run | Token-bucket throttling, multi-model `:free` fallback list, aggressive batching (<25 calls/trip), and SQLite caching so interrupted runs resume cleanly. |
| **Free hotel price scraping fragility** | Missing or stale nightly rates | Run hotel lookups only on top 50% feasible paths; gracefully degrade to estimated price bands + pre-filled Google Hotels/Booking deep links; offer drop-in SerpApi adapter as a low-cost toggle. |
| **Incomplete halal/vegetarian metadata in OSM** | Missed or mismatched restaurants | Combine OSM tags with DuckDuckGo/Crawl4AI menu & review snippet checks, and let the LLM flag confidence (`confirmed` vs. `verify by phone`) alongside the restaurant's phone number. |
| **National Park timed-entry rules** | Arriving without a required permit | Query the official **NPS API** directly for park alerts/permits and automatically insert advance-booking reminders into the `.ics` export. |
| **LLM hallucinating drive times or opening hours** | Unfeasible daily schedules | Hard architectural boundary: LLMs never compute drive times, distances, or schedules—all timing comes strictly from ORS/OSRM and deterministic Python solvers. |
