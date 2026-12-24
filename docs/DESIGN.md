# AI Vacation Planner — System Design Document

**Version:** 1.2 (Updated with Phase 0 Intent Curator, Conditional Rules, 90-Min Basecamp Config & End-of-Phase Advice)  
**Date:** December 23, 2026  
**Source Requirements:** [`docs/AIVacationPlanner.md`](./AIVacationPlanner.md) | [`docs/design-review.txt`](./design-review.txt)  
**Target Use Case:** Personal, non-commercial, budget-optimized family road-trip planning powered by OpenRouter (user-configured free/budget-capped models) and open-source/free tooling.

---

## 1. Executive Summary & Design Philosophy

Planning a multi-day family road trip on a budget is a **constrained multi-objective optimization problem** balancing **wow factor**, **driving fatigue**, **cost**, **novelty**, **historical weather suitability**, **dietary constraints**, and **strict daily time windows**.

While LLMs excel at understanding free-form preferences, synthesizing online reviews into qualitative "wow" ratings, and reasoning about dietary/takeout suitability, they are unreliable at arithmetic, travel-time estimation, and strict time-window scheduling—especially on **OpenRouter's `:free` tier**, which enforces tight rate limits (RPM/RPD) and varies in tool-calling reliability.

Accordingly, this system uses a **Hybrid Neuro-Symbolic Architecture**:

1. **Deterministic Python Engines** handle all routing, distance/duration matrices, historical weather aggregation, reward math, daily time-window bin-packing, date-window comparisons, and cost arithmetic.
2. **OpenRouter LLM Agents (3-Tier Budget-Guarded Router)** handle only semantic tasks: parsing natural-language intent (preserving unparsed hints), scoring POI "wow" factor and visit duration from metadata + weather context, evaluating restaurant dietary fit (vegetarian/seafood/halal + takeout), and explaining trade-offs during human review.
3. **File-Based JSON Checkpointing** stores every intermediate stage as human-readable JSON on disk, enabling seamless **Human-in-the-Loop (HITL)** iteration across the three core phases without re-running expensive or rate-limited upstream calls.
4. **Aggressive Local Caching** (SQLite) caches all external API responses, historical weather normals, and LLM calls so iterative refinements cost zero extra API quota.

---

## 2. High-Level Architecture

```mermaid
flowchart TB
    UI["Streamlit Web UI + Interactive Folium Map / Typer CLI"]
    ORCH["Workflow Orchestrator (LangGraph State Machine)"]
    STATE["JSON Trip Workspace (trips/&lt;trip_id&gt;/*.json)"]
    CACHE["Local SQLite Cache + Spend Ledger (API, Weather, LLM)"]

    subgraph LLM_LAYER["LLM Gateway (OpenRouter 3-Tier Router)"]
        ROUTER["Tier 1 Paid (Budget-Capped) → Tier 2 User Free → Tier 3 Dynamic Any Free"]
    end

    subgraph PHASE1["Phase 1: Intention → Path Proposals"]
        P1A["Intent Parser Agent (Structured + Soft Hints)"]
        P1B["Corridor, POI &amp; Historical Weather Service"]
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
    ROUTER <--> CACHE
    P1B & P1D & P2A & P2B & P2C & P2D <--> CACHE
```

---

## 3. End-to-End Workflow (Phase 0 + 3 Planning Phases)

The workflow is modeled as a resumable state machine with **Phase 0 intent curation**, **three planning phases with explicit HITL gates**, and an **end-of-phase LLM advisor (`PhaseAdvisorAgent`)** that summarizes trade-offs and intent-improvement tips at the end of every phase.

### Phase 0: Intent Curator (`vplan curate`, Iterative Loop)
*Goal: Paraphrase messy, unstructured raw user intent (and any iterative addendums) into a clean, system-aligned curated intent before Phase 1 runs.*

- **`IntentCuratorAgent`** reads `00_raw_intent.md` (plus any `--addendum` / `--addendum-file` revisions), outputs a clean Markdown paraphrase (`00_curated_intent.md`) and structured sidecar (`00_curated_intent.json`) containing:
  - **`conditional_rules`**: Unstructured conditional instructions such as *"look for attraction X if passing through Y"* (`include_if_passing_through`) or *"do not visit Z"* (`avoid_if_passing_through` / `avoid_places`).
  - **`anchor_activities`**: Specific hikes or activities requested inside an anchor destination (e.g., *"Delicate Arch sunset hike in Arches NP"*).
  - **`city_basecamp_hints`** and **`ambiguities_and_questions`** for the user to confirm.
- Users can loop `vplan curate --trip-id <id> --addendum "..."` as many times as needed (`curator_version` increments each pass) until satisfied.

### Phase 1: Intention → Path Proposals (Steps 1–5 + End-of-Phase Advice)
*Goal: Generate, weather-check, score, and feasibility-check multiple candidate road-trip loops.*

| Step | Component | Type | Behavior |
| :--- | :--- | :--- | :--- |
| **1. Hybrid Intent Parsing** | `IntentParserAgent` | LLM + Pydantic | Consumes `00_curated_intent.json` (when present) or raw intent, extracts structured constraints into `01_intent.json`, merges `conditional_rules`, `anchor_activities`, `avoid_places`, `unparsed_hints`, `passes_held`, and configurable `max_poi_to_hotel_drive_minutes` (default `90.0` min). |
| **2. Corridor, POI & Weather Discovery** | `CorridorGenerator` + `OpenMeteoClient` | Deterministic (APIs) | Routes real highway alternatives (`OSRM`/`Geoapify`) across all 50 US states + DC + 13 Canadian provinces, generating **up to 12 candidate loops** (`<= 75%` POI overlap). Applies substring `avoid_places` exclusion and evaluates `conditional_rules` per loop to inject matching attractions when passing through the trigger city/corridor. Fetches **Open-Meteo** 5-year historical weather normals across sub-windows. |
| **3. POI Evaluation** | `POIEvaluatorAgent` | LLM (Batched) + APIs | Prompts the LLM in batches (10–15 POIs/call) with an explicit 1–10 wow rubric, `unparsed_hints`, and `anchor_activities` (so requested hikes are factored into visit hours and wow scores) to assign `wow_score`, `recommended_duration_hrs`, `weather_advisory`, and `novelty_tag`. |
| **4. Path Reward Scoring** | `RewardEngine` | Deterministic | Calculates each candidate loop's reward per sub-window accounting for `passes_held` net fees, weather suitability, and `user_override` edits. |
| **5. Feasibility & Day-Packing** | `FeasibilitySolver` | Deterministic | Orders POIs strictly by cumulative road-mile marker, clusters nearby POIs into multi-night basecamp hubs using configurable `max_poi_to_hotel_drive_minutes` (default `90` min ≈ ~61.5 mi radius), packs days (`<= 12h` std, `<= 14h` max 2 stretch days, `<= 10 PM` arrival), flags under-filled trips with refinement suggestions, and keeps the **top `K` (default 3) feasible paths**. |
| **5b. End-of-Phase Advisor** | `PhaseAdvisorAgent` | LLM (w/ offline fallback) | Synthesizes Phase 1 findings, weather trade-offs, timed-entry/heat warnings, and actionable Round-2 intent improvement tips into `05_phase1_advice.json`, terminal summary panel, and `exports/phase1_summary.md`. |

> **HITL Loop 1:** Review ranked feasible loops, the interactive map, and the **End-of-Phase 1 Advice**. Either tweak `03_evaluated_pois.json` and run `vplan rescore` (offline, zero LLM calls), run `vplan refine` (`--radius-miles`, `--shorten-days`, `--add-preferred`), or add an addendum via `vplan curate` and re-run Phase 1.

---

### Phase 2: Path Proposals → Booking Proposals & Cost Plan (Steps 6–9)
*Goal: Attach realistic lodging, grocery stops, dietary-compliant takeout restaurants, and total cost across flexible dates.*

| Step | Component | Type | Behavior |
| :--- | :--- | :--- | :--- |
| **6. Hotel Discovery** | `HotelDiscoveryService` | Deterministic + Scraper/API | For each overnight anchor town from Step 5, finds up to **3 candidate hotels** filtered for budget, high review rating (`>= 4.0/5` or `>= 8.0/10`), **free cancellation**, and **free breakfast** (preferred). Captures nightly rate, cancellation policy, breakfast flag, and booking link. |
| **7. Grocery Stop Finder** | `GroceryFinderService` | Deterministic (OSM/Places) | Finds two types of grocery stops: (a) **near each overnight hotel** (supermarkets/bakeries with packaged food, fruit, milk, bakery items), and (b) **on-route large department/supercenter stops** (Walmart Supercenter, Fred Meyer, Target, Costco, Kroger) spaced along long driving legs. |
| **8. Meal-Time Restaurant Discovery** | `RestaurantAgent` | Deterministic + LLM | Uses the **timestamped trajectory from Step 5** to pinpoint the family's expected geographic corridor during each meal window: **Breakfast** (`< 9:00 AM`, skipped if hotel serves breakfast), **Lunch** (`12:30–3:00 PM`), and **Dinner** (`6:00–9:00 PM`). Queries nearby restaurants and uses an LLM batch-filter (with `unparsed_hints` context) to pick **up to 3 budget-friendly, well-reviewed, takeout-ready options** matching `vegetarian`, `seafood`, or `halal` criteria—including **phone numbers** for calling ahead to order to-go. |
| **9. Date-Window & Cost Plan** | `CostOptimizer` | Deterministic | Evaluates valid start dates within the flexible window (e.g., Early vs. Mid vs. Late August 2026) balancing **4 weekend days** (PTO efficiency), **historical weather suitability**, and **lodging price differences**. Computes total trip cost per path: lodging, park/museum entry fees (accounting for `passes_held`—e.g., `$0` for NPS parks if *America the Beautiful* is already owned, `$0` for state parks in owned state passes—or checking if buying a pass saves money), estimated fuel, and food budget. Eliminates the highest-cost paths and carries forward the **top ~3 best-value paths** (configurable `top_k_paths`, default `3`) to Phase 3. |

> **HITL Loop 2:** Compare surviving paths side-by-side on Reward vs. Total Cost vs. Weather Window, lock in your preferred date window, swap hotels, or star favorite restaurants. Only affected downstream calculations re-run.

---

### Phase 3: Booking Proposals → Detailed Daily Schedules (Step 10)
*Goal: Produce an execution-ready road-trip itinerary and booking checklist.*

| Step | Component | Type | Behavior |
| :--- | :--- | :--- | :--- |
| **10a. Minute-by-Minute Scheduler** | `ScheduleBuilder` | Deterministic | Generates a conflict-free daily timeline: wake-up time, breakfast (hotel vs. restaurant), departure time, driving legs with rest/grocery stops, POI arrival/departure windows (shifting desert/heat-sensitive hikes earlier based on `weather_advisory`), lunch & dinner takeout call-ahead reminders (30 min before arrival), and hotel check-in (`<= 10:00 PM`). |
| **10b. Ticket & Permit Checker** | `BookingChecklistService` | Deterministic + LLM | Flags time-sensitive reservations—especially **National Park timed-entry permits** (e.g., Rocky Mountain NP and Arches NP require summer timed-entry reservations on Recreation.gov)—with exact booking windows and direct URLs. |
| **10c. Exporter** | `ExportService` | Deterministic | Outputs: (1) `10_daily_schedules.json`, (2) clean **Markdown / printable PDF road-trip guide**, (3) **Interactive HTML Map** (Folium), (4) **Google Maps daily route deep-links**, and (5) **`.ics` calendar file** with ticket-purchase reminders. |

> **HITL Loop 3:** Request schedule tweaks (e.g., *"Start Day 4 at 7:00 AM to beat Arches heat"* or *"Swap Day 6 dinner to Option #2"*) via UI or natural language; the scheduler re-computes affected timestamps immediately.

---

## 4. JSON State & Hybrid Intent Schema Design

All state between steps lives as human-readable JSON inside a per-trip workspace folder so you can inspect, version-control, or manually edit any step.

### Trip Workspace Layout
```text
trips/
└── 2026-08-rocky-arches/
    ├── 00_raw_intent.md            # Your original free-form intent text
    ├── 01_intent.json              # Parsed constraints + passes + soft prefs + unparsed_hints
    ├── 02_corridors_and_pois.json  # Candidate loops, raw POIs & historical weather profiles
    ├── 03_evaluated_pois.json      # POIs with wow_score, duration, hours, net fees, weather
    ├── 04_scored_paths.json        # Ranked loops + user overrides (HITL 1)
    ├── 05_feasible_paths.json      # Day-packed loops with timestamped trajectories
    ├── 06_hotels.json              # Up to 3 hotels per overnight stop
    ├── 07_groceries.json           # Hotel-adjacent & on-route supercenters
    ├── 08_restaurants.json         # Up to 3 veg/seafood/halal takeout spots per meal
    ├── 09_cost_plans.json          # Date-window, weather & total cost comparison (HITL 2)
    ├── 10_daily_schedules.json     # Final minute-by-minute itineraries (HITL 3)
    └── exports/
        ├── itinerary.md
        ├── route_map.html
        └── trip_calendar.ics
```

### Handling Semi-Structured Intent (`01_intent.json`)

Because natural-language trip intent often contains hints, passes, and soft preferences that do not fit rigid fields, `01_intent.json` uses a **structured-core + semantic-overflow** pattern:

```json
{
  "trip_id": "2026-08-rocky-arches",
  "raw_intent_text": "Vacation in August 2026... We always carry America the Beautiful pass...",
  "origin": { "name": "Bothell, WA", "lat": 47.7623, "lon": -122.2054 },
  "date_window": {
    "start_earliest": "2026-08-01",
    "end_latest": "2026-08-31",
    "preferred_days": 9,
    "max_days": 11,
    "target_weekend_days": 4,
    "weather_sub_windows": [
      { "label": "early_aug", "start": "2026-08-01", "end": "2026-08-10" },
      { "label": "mid_aug",   "start": "2026-08-11", "end": "2026-08-20" },
      { "label": "late_aug",  "start": "2026-08-21", "end": "2026-08-31" }
    ]
  },
  "mandatory_anchors": [
    { "name": "Rocky Mountain National Park", "type": "national_park" },
    { "name": "Arches National Park", "type": "national_park" }
  ],
  "preferred_places": [
    { "name": "Canyonlands National Park", "boost": 1.25, "reason": "Mentioned as nice-to-have if time allows" }
  ],
  "avoid_places": [],
  "passes_held": {
    "america_the_beautiful": true,
    "state_park_passes": ["WA"],
    "other_memberships": []
  },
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
  "unparsed_hints": [
    "Extended family group; prefer scenic overlooks and moderate walks over strenuous backcountry hikes.",
    "Bringing some dry/packaged food from home."
  ],
  "parser_assumptions": [
    "Defaulted vehicle MPG to 28.0 and gas price to $3.80/gal (editable)."
  ],
  "scoring_weights": {
    "drive_penalty_per_hour": 1.0,
    "novelty_bonus": 1.2,
    "weather_weight": 0.25
  },
  "vehicle": { "mpg": 28.0, "est_gas_price_usd": 3.80 }
}
```

> **Preserving Human Edits & Unparsed Hints:**
> - `unparsed_hints` and `raw_intent_text` are injected into downstream LLM prompts (`POIEvaluatorAgent`, `RestaurantAgent`, `ScheduleBuilder`) so nuanced human context is never lost.
> - Every scored POI/hotel/restaurant object includes a `user_override` field so manual tweaks survive re-runs.

---

## 5. Technology Stack & API Authentication (Google Login / Zero-Login First)

Per your preference, every free external API is chosen to require **either zero login/key** or **Sign in with Google** (avoiding creating standalone username/password accounts wherever possible).

| Layer | Free / Open-Source Choice (Default) | Auth / Login Method | Optional Low-Cost Upgrade |
| :--- | :--- | :--- | :--- |
| **Language & Packaging** | **Python 3.11+** + **`uv`** + **`Pydantic v2`** | Local (None) | — |
| **Agent Orchestration** | **LangGraph** (MIT) + **OpenAI Python SDK** | Local (None) | — |
| **LLM Provider** | **OpenRouter** (`https://openrouter.ai/api/v1`) with 3-tier budget-guarded router | **Sign in with Google** → API key | Optional `paid_model` + `max_budget_usd` cap in `config/models.yaml`. |
| **Routing & Drive Times** | **OSRM** (public demo or self-hosted Docker) + **Geoapify Routing** (3,000 req/day free) | OSRM: **None** / Geoapify: **Sign in with Google** | **Google Routes API** (**Google Cloud / Google Login**; free monthly tier + traffic). |
| **Historical Weather** | **Open-Meteo Historical Weather API** (`archive-api.open-meteo.com`) | **None (Zero login, no API key)** | — |
| **Parks & Landmarks** | **OSM Overpass API** + **Wikipedia/Wikidata API** + **National Park Service (NPS) API** | OSM & Wiki: **None** / NPS (`api.data.gov`): 1-field email form (no password/account) | **Google Places API (New)** (**Google Login**; free monthly tier; best ratings & hours). |
| **Grocery Stores** | **OSM Overpass API** | **None** | **Google Places API (New)** (**Google Login**). |
| **Restaurants & Dietary** | **OSM Overpass** + **DuckDuckGo (`ddgs`)** + **Crawl4AI** | **None** | **Tavily** (**Sign in with Google**; 1,000 free/mo) or **Google Places API**. |
| **Hotel Search & Prices** | **Playwright / Crawl4AI** targeted lookup + pre-filled Google Hotels/Booking deep links | **None** | **SerpApi** (**Sign in with Google**; free monthly credits for Google Hotels JSON). |
| **Optimization / Scheduling** | **Python + Google OR-Tools** + **`shapely`** / **`geopy`** | Local (None) | — |
| **UI & Maps** | **Streamlit** + **Folium / Leaflet** + **Typer** (CLI) | Local (None) | — |
| **Caching & Spend Ledger** | **JSON files** (trip state) + **SQLite** (cache + LLM spend ledger) | Local (None) | — |

> **API Key Storage:** All API keys live in a local `.env` file (gitignored), with a `.env.example` template. The system runs Milestone 1 end-to-end with **only `OPENROUTER_API_KEY`** (signed in via Google) as a hard requirement—routing (OSRM), weather (Open-Meteo), POIs (OSM + Wikipedia), and geocoding (Nominatim) all work with **zero API keys**, while optional keys (Geoapify/Google Routes, NPS) automatically upgrade accuracy when present.

---

## 6. OpenRouter 3-Tier Model Routing & Spend Control

Directly implementing your 3-rule model policy in `config/models.yaml`:

```yaml
llm:
  # Tier 1 (Optional): Paid model with strict cumulative USD cap.
  # Leave paid_model null or max_budget_usd: 0 to stay 100% free.
  paid_model: null                  # e.g., "google/gemini-2.5-flash" or "deepseek/deepseek-chat"
  max_budget_usd: 0.00              # Hard total spend limit across the trip/app

  # Tier 2 (Required): Your chosen primary free model on OpenRouter.
  primary_free_model: "meta-llama/llama-3.3-70b-instruct:free"

  # Tier 3 (Automatic): If Tier 1 & Tier 2 hit quota/429/503, query OpenRouter's
  # /api/v1/models catalog and pick any available :free model automatically.
  enable_dynamic_free_fallback: true
  dynamic_free_preferences:
    min_context_length: 16384
    exclude_patterns: ["vision-only", "embed"]
    cooldown_seconds_on_429: 300

  # Rate limiting & reliability
  max_requests_per_minute: 12
  request_timeout_seconds: 60
  max_schema_repair_attempts: 1
```

### Exact Routing Decision Flow
1. **Cache Check First:** Compute `SHA-256(system_prompt + user_prompt + response_schema_hash)`. If present in SQLite `llm_cache`, return immediately ($0 cost, 0 API calls).
2. **Tier 1 (Paid, Budget-Guarded):** If `paid_model` is configured and `max_budget_usd > 0`:
   - Query SQLite `llm_usage` table for cumulative `actual_cost_usd`.
   - Estimate worst-case cost of the current request from OpenRouter's cached model pricing (`prompt_tokens * prompt_price + max_tokens * completion_price`).
   - If `spent + est_cost <= max_budget_usd` and `paid_model` is not in cooldown → call `paid_model`, record actual cost from OpenRouter response metadata (`usage.cost` or generation lookup) into `llm_usage`.
   - Otherwise, log `BUDGET_CAP_REACHED` and seamlessly fall back to Tier 2.
3. **Tier 2 (User's Primary Free Model):** If `primary_free_model` is not in cooldown → call `primary_free_model`. On `429` / `402` / `503` / quota error, mark it in cooldown for `cooldown_seconds_on_429` and fall back to Tier 3.
4. **Tier 3 (Dynamic Any-Available Free Model):** Fetch/read cached OpenRouter `/api/v1/models` list, filter `pricing.prompt == "0"` and `pricing.completion == "0"` (or `:free` ID), filter out models in cooldown, rank by context length + general text capability, and iterate until one succeeds or all free models are exhausted.

---

## 7. Core Algorithms & Optimization Details

### 7.1 Route-First Candidate Loops & Generic US/Canada Discovery (Step 2)
1. **Start with Real Road Directions (Not a Geodesic Circle):** Query `OSRMProvider.route_alternatives` / `GeoapifyProvider` for the actual major highway routes (including alternative highways) connecting `origin` and `mandatory_anchors` in both CW and CCW orientations.
2. **Generic US & Canada Region Detection:** Dynamically detect which of the 50 US states (+ DC) and 13 Canadian provinces/territories intersect the routed highway corridors (zero hard-coded regional state lists).
3. **Multi-Category & City-Anchor POI Discovery:** Query **NPS API** (for detected US states), **OSM Overpass API** (explicitly targeting State/Provincial Parks like *Valley of Fire*, Natural Wonders, Museums, and Architecture), and **Wikipedia Geosearch** both along sampled highway corridor points and in a dedicated radius around every anchor hub (so city anchors like *Moab* or *Denver* automatically discover surrounding parks).
4. **Up to 12 Candidate Loops (`<= 75%` POI Overlap):** Pair base highway alternatives, single-magnet detours, and outbound/return magnet combinations (allowing up to `75%` POI Jaccard overlap), projecting every POI onto its **cumulative road-mile marker** along the directional loop.

### 7.2 Historical Weather Suitability (Step 2 & 3)
- Split the target travel month into sub-windows (e.g., **Early August: Aug 1–10**, **Mid August: Aug 11–20**, **Late August: Aug 21–31**).
- For each POI (clustered by ~25-mile grid cells to minimize requests), query **Open-Meteo Historical Archive** for the same calendar days across the past **5 years** (`temperature_2m_max`, `temperature_2m_min`, `precipitation_sum`, `weather_code`).
- Compute deterministic weather metrics per sub-window:
  - `avg_high_f`, `avg_low_f`, `pct_rainy_days`, `pct_extreme_heat_days` (`>= 95°F`), `pct_thunderstorm_days`.
  - Apply category-aware suitability scoring:
    - **Outdoor parks / hikes** penalize extreme heat (`>= 95°F`), heavy rain, or frequent thunderstorms (`0.5–1.0` multiplier) and attach advisories (e.g., *"Late Aug is 5°F cooler than Early Aug; hike before 10 AM"*).
    - **Indoor museums / architecture** are minimally penalized by heat or rain (`0.95–1.0`).

### 7.3 Reward Formula (Step 4)
For each path $P$ and weather sub-window $W$:
$$\text{Reward}(P, W) = \sum_{i \in P} \big(\text{wow}_i \times \text{duration}_i \times \text{novelty}_i \times \text{pref\_boost}_i \times \text{weather\_factor}_{i,W}\big) - \alpha \cdot \text{total\_drive\_hours}(P)$$

- `pref_boost_i`: `1.0` default; `1.15–1.35` if matched in `preferred_places`.
- `weather_factor_{i,W}`: `0.6–1.0` blended by `weather_weight` so a great park with manageable morning heat isn't blindly dropped, while clearly showing whether Early vs. Late August scores better.

### 7.4 Route-Ordered Day-Packing, Basecamp Hubs & Multi-Round Refinement (Steps 5 & 8)
- Orders POIs strictly by their cumulative road-mile marker along the travel path (`order_pois_along_route`).
- **Basecamp / Hub-and-Spoke Clustering:** Groups consecutive close POIs (`<= 45 miles`, e.g., Arches NP + Canyonlands NP + Dead Horse Point SP near Moab) into a shared multi-night basecamp hotel hub, accounting for back-and-forth `hub -> POI -> hub` day-trip driving.
- Enforces `driving <= 12h` (prefer `< 9h`), `active_hours <= 12h` (`<= 14h` on at most 2 stretch days), `hotel_arrival <= 22:00`, and records an interpolated `(timestamp, lat, lon)` trajectory for Step 8 meal-time restaurant searches.
- **Multi-Round Refinement Loop:** If a packed trip is noticeably shorter than `preferred_days` (under-filled because anchors are close), emits actionable `refinement_suggestions` (widen `corridor_search_radius_miles`, add a detour preferred destination, or shorten vacation days) executed via `vplan refine` as Round `N+1`.

### 7.5 Flexible Date-Window & Cost Optimization (Step 9)
- Evaluates candidate `(start_date, end_date)` pairs maximizing **4 weekend days** (PTO efficiency) while comparing lodging prices and weather suitability across Early/Mid/Late August.
- Applies `passes_held` directly (e.g., `$0` for NPS parks if `america_the_beautiful == true`, `$0` for state parks in `state_park_passes`).

---

## 8. Phased Implementation Roadmap

1. **Milestone 1 — Core Foundation & Phase 1 (Steps 1–5)** *(Detailed in [`docs/MILESTONE1_LLD.md`](./MILESTONE1_LLD.md))*
   - Project scaffolding, Pydantic schemas, SQLite cache + spend ledger, 3-tier OpenRouter gateway.
   - Hybrid `IntentParserAgent`, OSRM/Geoapify routing, NPS + OSM + Wikipedia POI discovery, Open-Meteo historical weather profiler, batched `POIEvaluatorAgent`, `RewardEngine`, `FeasibilitySolver`, CLI + Folium HTML map export.
2. **Milestone 2 — Phase 2 Bookings & Cost Plan (Steps 6–9)**
   - Hotel discovery, grocery finder, meal-time restaurant agent, and date-window cost optimizer.
3. **Milestone 3 — Phase 3 Detailed Schedules & Exporters (Step 10)**
   - Minute-by-minute scheduler, timed-entry permit checker, Markdown/PDF guide, Google Maps links, `.ics` export.
4. **Milestone 4 — Streamlit HITL UI & Polish**
   - Interactive tables, live weight sliders, map explorer, and natural-language feedback loops.
