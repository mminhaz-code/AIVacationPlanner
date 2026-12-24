# Milestone 1 — Low-Level Design (LLD)

**Scope:** Core Foundation + Phase 0 (Intent Curator) + Phase 1 (`Curated Intent → Candidate Loops → Historical Weather → Evaluated POIs → Scored & Feasible Paths + End-of-Phase Advice + Interactive Map`)  
**Covers Steps:** Phase 0 + Steps 1 through 5 of `docs/AIVacationPlanner.md` + HITL Loop 1 & Multi-Round Refinement (CLI-driven)  
**Parent Design:** [`docs/DESIGN.md`](./DESIGN.md) | [`docs/design-review.txt`](./design-review.txt)  
**Date:** December 23, 2026

---

## 1. Milestone 1 Goals & Exit Criteria

At the end of Milestone 1, running the CLI workflow against your trip intent file (`vplan init` → `vplan curate` → `vplan run-phase1`) will:

1. **Phase 0 (`vplan curate`)**: Iteratively paraphrase raw intent + any human `--addendum` inputs into `00_curated_intent.md` and `00_curated_intent.json`, extracting `conditional_rules`, `anchor_activities`, `avoid_places`, `city_basecamp_hints`, and clarifying questions.
2. **Step 1 (`IntentParserAgent`)**: Parse the curated intent into `01_intent.json`, merging `conditional_rules`, `anchor_activities`, `avoid_places`, `passes_held`, and configurable `max_poi_to_hotel_drive_minutes` (default `90.0` min from `config/models.yaml`).
3. **Step 2 (`CorridorGenerator`)**: Route real highway alternatives across all 50 US states + DC + 13 Canadian provinces (`tools/regions.py`), generate **up to 12 candidate loops** (`<= 75%` POI overlap), apply substring `avoid_places` exclusion and conditional rule attraction injection, discover multi-category POIs (NPS, OSM Overpass + Wikipedia Geosearch), and fetch **5-year Open-Meteo historical weather normals** → `02_corridors_and_pois.json`.
4. **Step 3 (`POIEvaluatorAgent`)**: Evaluate POIs in batched OpenRouter LLM calls (injecting `anchor_activities` and a 1–10 wow rubric) → `03_evaluated_pois.json`.
5. **Step 4 & 5 (`RewardEngine` + `FeasibilitySolver`)**: Score rewards across weather windows (`04_scored_paths.json`), order POIs by cumulative road-mile marker, cluster POIs into multi-night basecamp hubs within configurable `max_poi_to_hotel_drive_minutes` (default 90 min), pack days (`<= 12h` std, `<= 14h` max 2 stretch days, `<= 10 PM` arrival), detect under-filled trips, and select the **top `K` (default 3) feasible paths** → `05_feasible_paths.json`.
6. **End-of-Phase Advice (`PhaseAdvisorAgent`)**: Summarize trade-offs, practical warnings, and Round-2 intent improvement tips into `05_phase1_advice.json`, terminal Rich panel, and `exports/phase1_summary.md` (with deterministic offline fallback on `vplan rescore`).
7. **HITL & Refinement**: Support instant offline `vplan rescore`, multi-round `vplan refine` (`--radius-miles`, `--shorten-days`, `--add-preferred`), and interactive Folium map (`exports/phase1_loops.html`).

---

## 2. Exact File & Package Layout for Milestone 1

```text
C:\w\AIVacationPlanner\
├── pyproject.toml                       # Python >=3.11, dependencies, pytest config
├── .env.example                         # OPENROUTER_API_KEY, optional NPS_API_KEY, GEOAPIFY_API_KEY
├── config/
│   └── models.yaml                      # 3-tier OpenRouter model & budget configuration
├── src/
│   └── vacation_planner/
│       ├── __init__.py
│       ├── config.py                    # Settings loader (YAML + .env via pydantic-settings)
│       ├── storage/
│       │   ├── __init__.py
│       │   ├── sqlite_store.py          # Unified SQLite DB: api_cache, llm_cache, llm_usage, model_cooldowns
│       │   └── workspace.py             # Read/write/merge versioned JSON files in trips/<trip_id>/
│       ├── models/
│       │   ├── __init__.py
│       │   ├── common.py                # GeoPoint, OpeningHours, UserOverride, SubWindow
│       │   ├── advice.py                # ConditionalRule, AnchorActivity, CuratedIntent, PhaseAdvice
│       │   ├── intent.py                # TripIntent, PassesHeld, PlaceTarget, DrivingLimits (90m basecamp)
│       │   ├── weather.py               # WeatherWindowStats, POIWeatherProfile
│       │   ├── poi.py                   # RawPOI, EvaluatedPOI
│       │   └── path.py                  # CorridorLoop, ScoredPath, DayPlan, TrajectoryPoint, FeasiblePath
│       ├── llm/
│       │   ├── __init__.py
│       │   ├── router.py                # 3-tier OpenRouterGateway (BudgetGuard + Fallback + Cooldowns)
│       │   ├── json_repair.py           # Fence stripping + 1-turn Pydantic error repair
│       │   └── prompts/
│       │       ├── intent_curator.md    # Phase 0 iterative intent curation prompt
│       │       ├── intent_parser.md     # Step 1 structured intent extraction prompt
│       │       ├── poi_evaluator.md     # Step 3 batched POI evaluation prompt
│       │       └── phase_advisor.md     # End-of-phase advice synthesis prompt
│       ├── tools/
│       │   ├── __init__.py
│       │   ├── regions.py               # Generic 50 US states + DC + 13 Canadian provinces bounding boxes
│       │   ├── geocoding.py             # Nominatim geocoder (cached, 1 req/sec polite throttle)
│       │   ├── routing.py               # RoutingProvider protocol + OSRMProvider + GeoapifyProvider
│       │   ├── weather.py               # OpenMeteoClient (5-year daily archive + sub-window aggregator)
│       │   ├── nps.py                   # National Park Service API client (optional key, graceful fallback)
│       │   └── osm.py                   # Overpass API + Wikipedia Geosearch enrichment
│       ├── agents/
│       │   ├── __init__.py
│       │   ├── intent_curator.py        # Phase 0: Iterative IntentCuratorAgent
│       │   ├── intent_agent.py          # Step 1: Hybrid IntentParserAgent
│       │   ├── poi_eval_agent.py        # Step 3: Batched POIEvaluatorAgent (10-15 POIs/call)
│       │   └── phase_advisor.py         # End-of-phase: PhaseAdvisorAgent (LLM + offline fallback)
│       ├── engines/
│       │   ├── __init__.py
│       │   ├── corridors.py             # Step 2: Route-first corridors + conditional rules + avoid filter
│       │   ├── reward.py                # Step 4: Deterministic RewardEngine + HITL override merger
│       │   └── feasibility.py           # Step 5: Route-mile day-packer + configurable 90m basecamps
│       ├── exporters/
│       │   ├── __init__.py
│       │   └── phase1_report.py         # Folium HTML map + Markdown report with End-of-Phase Advice
│       └── cli.py                       # Typer CLI (init, curate, run-phase1, refine, rescore, spend)
└── tests/
    ├── test_llm_router.py               # 3-tier fallback, budget cap enforcement, dynamic free discovery
    ├── test_weather.py                  # Open-Meteo aggregation & category suitability scoring
    ├── test_reward.py                   # Reward math, passes_held, preferred_places, user_override
    ├── test_feasibility.py              # 12h/14h stretch days, 10 PM cutoff, basecamps, underfill
    ├── test_corridors_and_regions.py    # Generic US/Canada regions, OSM/Wiki classification, wow rubric
    ├── test_phase0_and_advice.py        # Phase 0 curator, conditional rules, 90m basecamp, PhaseAdvisorAgent
    └── fixtures/
        └── sample_intent_aug2026.md     # Sample August 2026 road-trip intent
```

---

## 3. Core Dependencies (`pyproject.toml`)

All dependencies are 100% open-source and install cleanly on Windows via `uv` or `pip`:

| Package | Purpose |
| :--- | :--- |
| `pydantic>=2.9`, `pydantic-settings>=2.6` | Strict JSON schemas, validation, `.env` loading |
| `httpx>=0.27` | Async/sync HTTP client with retries & timeouts |
| `openai>=1.55` | Official OpenAI-compatible SDK pointed at OpenRouter |
| `pyyaml>=6.0` | Reading `config/models.yaml` |
| `typer>=0.12`, `rich>=13.9` | Clean CLI with progress bars & formatted tables |
| `shapely>=2.0`, `geopy>=2.4` | Bounding ellipses, corridor buffering, geodesic distances |
| `folium>=0.18` | Standalone interactive Leaflet HTML maps |
| `tenacity>=9.0` | Exponential backoff + jitter for transient HTTP errors |
| `pytest>=8.3`, `respx>=0.21` | Unit tests and HTTP mocking (zero live API calls in CI/tests) |

*(Note: `langgraph` is intentionally deferred until Milestone 2/4 or kept lightweight; in Milestone 1, the deterministic step runner in `cli.py` + JSON checkpoints gives simpler debugging and zero framework overhead while keeping clean step interfaces that plug directly into LangGraph later.)*

---

## 4. Storage Layer (`storage/sqlite_store.py` & `storage/workspace.py`)

### 4.1 SQLite Schema (`cache/planner.db`)

```sql
-- 1. External API response cache (OSRM, OSM, NPS, Open-Meteo, Nominatim, OpenRouter catalog)
CREATE TABLE IF NOT EXISTS api_cache (
    cache_key   TEXT PRIMARY KEY,          -- SHA-256(provider + normalized_params)
    provider    TEXT NOT NULL,             -- 'osrm', 'open_meteo', 'overpass', 'nps', 'openrouter_models'
    response    TEXT NOT NULL,             -- Raw JSON string
    created_at  REAL NOT NULL,             -- Unix timestamp
    ttl_seconds INTEGER NOT NULL           -- e.g., 30d for weather/routing, 6h for openrouter_models
);

-- 2. LLM structured output cache
CREATE TABLE IF NOT EXISTS llm_cache (
    prompt_hash    TEXT PRIMARY KEY,       -- SHA-256(task_name + schema_version + system + user)
    model_used     TEXT NOT NULL,
    parsed_json    TEXT NOT NULL,
    created_at     REAL NOT NULL
);

-- 3. Cumulative LLM spend & quota ledger (enforces paid_model max_budget_usd)
CREATE TABLE IF NOT EXISTS llm_usage (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp         REAL NOT NULL,
    trip_id           TEXT,
    task_name         TEXT NOT NULL,       -- 'intent_parse', 'poi_eval_batch_1'
    model_id          TEXT NOT NULL,
    tier              TEXT NOT NULL,       -- 'tier1_paid', 'tier2_user_free', 'tier3_dynamic_free'
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    actual_cost_usd   REAL NOT NULL DEFAULT 0.0,
    status            TEXT NOT NULL        -- 'success', 'rate_limited', 'error'
);

-- 4. Circuit-breaker cooldowns for rate-limited / down models
CREATE TABLE IF NOT EXISTS model_cooldowns (
    model_id        TEXT PRIMARY KEY,
    cooldown_until  REAL NOT NULL,         -- Unix timestamp
    reason          TEXT NOT NULL          -- '429_rate_limit', '503_unavailable', 'quota_exceeded'
);
```

### 4.2 Workspace Manager (`storage/workspace.py`)
- `save_stage(trip_id: str, stage_file: str, model: BaseModel) -> Path`: Writes formatted JSON (`indent=2`) atomically (write `.tmp` then `os.replace`) so a crash never corrupts state.
- `load_stage(trip_id: str, stage_file: str, schema: type[T]) -> T`: Validates JSON back into Pydantic model.
- `merge_poi_overrides(new_pois: list[EvaluatedPOI], existing_file: Path) -> list[EvaluatedPOI]`: Copies any non-null `user_override` from an existing `03_evaluated_pois.json` onto newly generated POIs matched by `poi_id`.

---

## 5. LLM Gateway — 3-Tier OpenRouter Router (`llm/router.py`)

### 5.1 Configuration (`config/models.yaml`)
```yaml
llm:
  # Tier 1: Optional paid model + hard cumulative USD budget cap
  paid_model: null
  max_budget_usd: 0.0

  # Tier 2: User-selected primary free model
  primary_free_model: "meta-llama/llama-3.3-70b-instruct:free"

  # Tier 3: Automatic discovery of any available free model on OpenRouter
  enable_dynamic_free_fallback: true
  dynamic_free_min_context: 16384
  dynamic_free_preferred_families: ["llama", "qwen", "deepseek", "gemini", "mistral", "gemma"]
  cooldown_seconds: 300

  # Throttling & reliability
  max_rpm: 12
  timeout_seconds: 60
  max_repair_attempts: 1
```

### 5.2 Class Contract & Exact Execution Logic

```python
class OpenRouterGateway:
    def __init__(self, settings: LLMSettings, store: SQLiteStore, api_key: str): ...

    def complete_structured(
        self,
        *,
        task_name: str,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        trip_id: str | None = None,
        max_tokens: int = 2500,
        temperature: float = 0.2,
    ) -> T: ...
```

**Step-by-step execution inside `complete_structured`:**
1. **Cache lookup:** Compute `prompt_hash = sha256(task_name + response_model.model_json_schema() + system_prompt + user_prompt)`. If hit in `llm_cache`, validate with `response_model.model_validate_json(...)` and return.
2. **Candidate model resolution (`_resolve_candidate_models()`):**
   - **Check Tier 1:** If `settings.paid_model` is set AND `settings.max_budget_usd > 0`:
     - Read `spent = store.get_total_spend_usd()`.
     - Look up `paid_model` pricing from cached `GET https://openrouter.ai/api/v1/models` (TTL 6h).
     - Compute `est_max_cost = (est_prompt_tokens * prompt_price) + (max_tokens * completion_price)`.
     - If `spent + est_max_cost <= settings.max_budget_usd` and not in `model_cooldowns` → enqueue `(paid_model, "tier1_paid")`.
     - Else log warning: `"Paid budget cap ($X / $Y) reached; falling back to primary free model."`
   - **Check Tier 2:** If `settings.primary_free_model` is not in `model_cooldowns` → enqueue `(primary_free_model, "tier2_user_free")`.
   - **Check Tier 3:** If `settings.enable_dynamic_free_fallback`:
     - Query cached `/api/v1/models`.
     - Filter models where `float(pricing.prompt) == 0.0 and float(pricing.completion) == 0.0` (or ID ends with `:free`) and `context_length >= dynamic_free_min_context`.
     - Exclude models already enqueued or in `model_cooldowns`.
     - Sort by: matches `dynamic_free_preferred_families` order, then descending `context_length`.
     - Append up to 8 dynamic candidates as `(model_id, "tier3_dynamic_free")`.
3. **Attempt Loop:**
   - Acquire token from local `TokenBucketRateLimiter(max_rpm)`.
   - Call `POST https://openrouter.ai/api/v1/chat/completions` with `response_format={"type": "json_object"}` (and fallback without `response_format` if a specific free model rejects that parameter with `400`).
   - **Error handling:**
     - `429` (rate limit / quota) or `402` (credits) or `502/503` (upstream down): record in `model_cooldowns` for `cooldown_seconds`, log to `llm_usage` with `status='rate_limited'`, and advance to next candidate in the queue!
   - **Cost accounting:** Extract `usage.prompt_tokens`, `usage.completion_tokens`, and `usage.cost` (if returned by OpenRouter; otherwise compute `prompt_tokens * prompt_price + completion_tokens * completion_price` from cached catalog) and insert into `llm_usage`.
   - **JSON extraction & repair (`json_repair.py`):**
     - Strip markdown code fences (` ```json ... ``` `) and extract the outermost `{...}` or `[...]`.
     - Validate against `response_model`.
     - If `ValidationError` and `repair_attempts < max_repair_attempts`: send a short follow-up repair call with the exact Pydantic error message.
   - Store validated JSON in `llm_cache` and return `T`.

---

## 6. Detailed Design of Steps 1–5

### Step 1: Hybrid Intent Parser (`agents/intent_agent.py` & `models/intent.py`)

**Input:** Raw Markdown/text file (e.g., `trips/2026-08-rocky-arches/00_raw_intent.md`).  
**Output:** `01_intent.json` (`TripIntent` Pydantic model).

**Key Pydantic Fields (`TripIntent`):**
```python
class PassesHeld(BaseModel):
    america_the_beautiful: bool = False
    state_park_passes: list[str] = Field(default_factory=list)   # 2-letter US state codes, e.g. ["WA", "UT"]
    other_memberships: list[str] = Field(default_factory=list)   # e.g. ["ASTC Science Museum Pass"]

class PlaceTarget(BaseModel):
    name: str
    category: str | None = None
    geo: GeoPoint | None = None                                  # Populated deterministically via Nominatim/NPS
    priority_boost: float = 1.0                                  # >1.0 for preferred_places
    notes: str | None = None

class TripIntent(BaseModel):
    trip_id: str
    raw_intent_text: str                                         # Always preserved verbatim
    origin: PlaceTarget
    date_window: DateWindow                                      # start_earliest, end_latest, preferred_days, max_days, target_weekend_days
    weather_sub_windows: list[SubWindow]                         # Auto-split into ~10-day chunks (Early/Mid/Late Aug)
    mandatory_anchors: list[PlaceTarget]                         # Hard constraints: must be in every candidate loop
    preferred_places: list[PlaceTarget] = Field(default_factory=list)  # Soft preferences: boost score, not mandatory
    avoid_places: list[str] = Field(default_factory=list)
    passes_held: PassesHeld = Field(default_factory=PassesHeld)
    interests: list[str]
    driving_limits: DrivingLimits
    dietary: DietaryPreferences
    lodging_preferences: LodgingPreferences
    unparsed_hints: list[str] = Field(default_factory=list)      # Anything that didn't fit structured fields
    parser_assumptions: list[str] = Field(default_factory=list)  # Defaults applied (shown to user)
    scoring_weights: ScoringWeights = Field(default_factory=ScoringWeights)
    vehicle: VehicleConfig = Field(default_factory=VehicleConfig)
```

**Post-LLM Deterministic Enrichment:**
1. Automatically generate `weather_sub_windows` from `date_window` (if span >= 21 days, split into 3 equal sub-windows like Early/Mid/Late August; if 11–20 days, split into 2; else 1).
2. Geocode `origin`, `mandatory_anchors`, and `preferred_places` using `NPSClient` (for National Parks) + `NominatimClient` (for cities/other places) so every anchor has exact `(lat, lon)`.

---

### Step 2: Corridor Generator, POI Discovery & Historical Weather (`engines/corridors.py`, `tools/weather.py`)

#### 2A. Routing Provider (`tools/routing.py`)
Protocol with two free implementations:
1. **`OSRMProvider` (Default, Zero-Login):** Uses public OSRM (`https://router.project-osrm.org`) or local Docker OSRM (`OSRM_BASE_URL` env var) for `/route/v1/driving/` (polylines + duration/distance) and `/table/v1/driving/` (NxN drive-time matrix in a single call!).
2. **`GeoapifyProvider` (Optional, Google-Login Free Tier — 3,000 req/day):** Activated automatically if `GEOAPIFY_API_KEY` is set in `.env`.

#### 2B. Route-First Corridor & Multi-Category POI Discovery (`engines/corridors.py`, `tools/regions.py`)
Instead of using an as-the-crow-flies geodesic circle around a midpoint:
1. **Query Real Highway Directions First:** Call `routing.route_alternatives(...)` (OSRM `alternatives=3` / Geoapify) between `origin` and `mandatory_anchors` in both CW and CCW orientations so major highway alternatives (e.g., northern I-90/Yellowstone vs. southern I-84/SLC) are captured naturally.
2. **Dynamic US & Canada Region Detection (`tools/regions.py`):** Detect which of the **50 US states (+ DC) and 13 Canadian provinces/territories** intersect the routed road polylines—no hard-coded state lists.
3. **Multi-Category & City-Anchor Discovery:** Query **NPS API** (for detected US states), **OSM Overpass API** (explicitly querying State/Provincial Parks like *Valley of Fire*, Natural Wonders, Museums, and Architecture), and **Wikipedia Geosearch** both around **every anchor hub** (so city anchors like *Moab* or *Denver* automatically discover surrounding parks) and along sampled points of the routed highways.
4. **Generate Up to 12 Candidate Paths (`<= 75%` POI Overlap):** Build candidate loops from the highway alternatives, single-magnet detours, and paired outbound/return magnets. Project every POI onto its **cumulative road-mile marker** (`poi_route_order_miles`) along the directional polyline so stops follow true travel order. Deduplicate only if POI Jaccard overlap exceeds `75%` or raw driving exceeds `max_days * max_daily_hours * 0.78`.

#### 2C. Historical Weather Profiler (`tools/weather.py`)
**API:** Open-Meteo Historical Weather API (`https://archive-api.open-meteo.com/v1/archive`) — **free, zero login, zero API key**.

**Optimization to minimize HTTP calls:**
- Spatially cluster POIs into `~0.4°` (~25-mile) grid buckets so nearby POIs (e.g., Arches NP, Dead Horse Point, Canyonlands Island in the Sky) share **one** historical weather lookup.
- Query the past **5 years** (e.g., `2021–2025` for an August 2026 trip) for `start_date`..`end_date` of the travel month with daily variables:
  `temperature_2m_max`, `temperature_2m_min`, `precipitation_sum`, `weather_code`.
- Cache results in SQLite `api_cache` with a 30-day TTL.

**Deterministic Suitability Calculation per Sub-Window (`early_aug`, `mid_aug`, `late_aug`):**
```python
class WeatherWindowStats(BaseModel):
    window_label: str                 # "early_aug"
    avg_high_f: float
    avg_low_f: float
    pct_rainy_days: float             # precipitation_sum >= 2.5 mm
    pct_extreme_heat_days: float      # temp_max >= 95°F
    pct_thunderstorm_days: float      # WMO weather_code in {95, 96, 99}
    suitability_score: float          # 0.4 to 1.0
    advisory: str                     # e.g., "Hot afternoons (avg 97°F); visit before 10 AM"
```
- **Outdoor categories** (`national_park`, `state_park`, `natural_wonder`):
  - Start at `1.0`.
  - Subtract heat penalty: `min(0.30, max(0, (avg_high_f - 88) * 0.02))` + `0.15 * pct_extreme_heat_days`.
  - Subtract rain/storm penalty: `0.25 * pct_rainy_days + 0.20 * pct_thunderstorm_days`.
  - Clamp to `[0.40, 1.00]`.
- **Indoor categories** (`museum`, `architecture`):
  - Clamp to `[0.90, 1.00]` (only minor penalty for severe storms affecting transit).

---

### Step 3: Batched POI Evaluation (`agents/poi_eval_agent.py`)

**Input:** Deduplicated `RawPOI` list across all candidate corridors + `TripIntent` (`unparsed_hints`, `passes_held`, `preferred_places`) + `POIWeatherProfile`.  
**Output:** `03_evaluated_pois.json` (`list[EvaluatedPOI]`).

**Batching & Prompt Rubric Strategy (Free-Model Friendly):**
- Group POIs into batches of **12 POIs per LLM call** (so ~45 unique POIs across all corridors = **only 4 LLM calls total**!).
- Every field on `_SinglePOIEval` includes an explicit Pydantic `Field(description=...)`, and both `poi_evaluator.md` and the user prompt supply an explicit **1.0–10.0 Wow Score Rubric**, field semantics, and a **few-shot JSON example** (e.g., *Valley of Fire State Park*) so free models score consistently.
- Each batch prompt includes POI metadata, `intent.unparsed_hints`, `intent.interests`, and Early/Mid/Late historical weather stats.
- **Deterministic Post-Processing (Passes & Fees):**
  - If `poi.covered_by_nps_pass` and `intent.passes_held.america_the_beautiful == True` → `effective_fee_usd = 0.0` (while keeping `list_entry_fee_usd` for transparency).
  - If `poi.category == "state_park"` and `poi.state_code in intent.passes_held.state_park_passes` → `effective_fee_usd = 0.0`.
  - Merge any existing `user_override` from a prior run.

---

### Step 4: Deterministic Reward Engine (`engines/reward.py`)

**Input:** `01_intent.json`, `02_corridors_and_pois.json`, `03_evaluated_pois.json`.  
**Output:** `04_scored_paths.json` (`list[ScoredPath]`).

For each candidate loop $P$ and each weather sub-window $W \in \{\text{early\_aug}, \text{mid\_aug}, \text{late\_aug}\}$:
1. Resolve effective values for each POI $i$ (applying `user_override` if present; skipping POIs where `user_override.excluded == True`).
2. Compute per-POI contribution:
   $$\text{poi\_value}(i, W) = \text{wow}_i \times \text{duration}_i \times \text{novelty}_i \times \text{pref\_boost}_i \times \big((1 - w_{\text{wx}}) + w_{\text{wx}} \cdot \text{weather\_suitability}_{i,W}\big)$$
   where $w_{\text{wx}} = \text{intent.scoring\_weights.weather\_weight}$ (default `0.25`).
3. Compute total path reward:
   $$\text{Reward}(P, W) = \sum_{i \in P} \text{poi\_value}(i, W) - \alpha \cdot \text{total\_drive\_hours}(P)$$
4. Record `best_weather_window = argmax_W Reward(P, W)` and store the full breakdown per sub-window so you can directly compare Early vs. Mid vs. Late August!

---

### Step 5: Deterministic Feasibility & Day-Packing Solver (`engines/feasibility.py`)

**Input:** `01_intent.json`, `04_scored_paths.json`, OSRM/Geoapify leg drive-time matrix.  
**Output:** `05_feasible_paths.json` (`list[FeasiblePath]`).

**Algorithm (Route-Ordered Packing + Basecamp Hubs + Pruning + Underfill Diagnostics):**
1. **Route-Order Sequencing:** Order stops strictly by `corridor.poi_route_order_miles` (cumulative road miles along the routed loop).
2. **Basecamp / Hub-and-Spoke Clustering (`group_into_basecamp_clusters`):** Group consecutive POIs within `45 miles` of each other (e.g., Moab area: Arches NP + Canyonlands NP + Dead Horse Point SP) into a single multi-night `basecamp_hub`. When consecutive stops span multiple days inside a cluster, the solver accounts for returning to the same basecamp hotel (`hub -> POI -> hub`) instead of changing hotels every night.
3. **Daily Limits & Trajectory:** Enforces `day_drive_hrs <= 12.0h` (prefer `< 9.0h`), `active_hours <= 12.0h` (up to `14.0h` on at most `2` stretch days), `arrival <= 22:00`, and records interpolated `(timestamp, lat, lon)` waypoints for Step 8 meal-time restaurant discovery.
4. **Overflow Pruning & Underfill Detection (Multi-Round Refinement):**
   - If `total_days > max_days`, iteratively drop the lowest value-density non-mandatory POI until `total_days <= max_days`.
   - If `total_days < preferred_days - 1`, set `is_underfilled = True` and populate `refinement_suggestions` prompting the user to run a subsequent round (`vplan refine`) with a wider corridor search radius, an added detour destination, or a shorter vacation duration.
5. **Top-K Phase Pruning (Default `K = 3`):** Sort feasible paths descending by `Reward(P, best_weather_window)`, eliminate bottom paths, and mark the **top `K` (default `3`)** paths with `selected_for_phase2 = True`.

---

## 7. CLI Interface for Milestone 1 (`cli.py`)

```bash
# 1. Initialize a trip workspace from your trip intent file
uv run vplan init --trip-id mytrip --intent mytrip_intent.md

# 2. Run Phase 1 end-to-end (Steps 1-5 + HTML map + Markdown report)
uv run vplan run-phase1 --trip-id mytrip

# 3. HITL Loop 1: Re-run Steps 4-5 offline after editing overrides/weights (zero LLM calls)
uv run vplan rescore --trip-id mytrip --top-k 3

# 4. Subsequent Refinement Round (e.g., if trip is under-filled: widen radius, add detour, or shorten days)
uv run vplan refine --trip-id mytrip --radius-miles 100 --add-preferred "Yellowstone National Park"

# 5. Inspect cumulative OpenRouter spend & model fallback stats
uv run vplan spend --trip-id mytrip
```

---

## 8. Verification & Test Plan (`tests/`)

Before declaring Milestone 1 complete, all unit tests must pass offline (using `respx` HTTP mocks):

| Test Suite | What It Verifies |
| :--- | :--- |
| `test_llm_router.py` | (1) Tier 1 paid model executes while under `max_budget_usd` and stops at the cap; (2) Fallback to Tier 2 `primary_free_model`; (3) On `429`, discovers Tier 3 dynamic free model via `/api/v1/models`; (4) Cooldown circuit-breaker; (5) JSON fence stripping & 1-turn Pydantic repair; (6) SQLite cache hit. |
| `test_weather.py` | (1) Open-Meteo 5-year archive aggregates into Early/Mid/Late sub-windows; (2) Outdoor desert heat penalty vs. indoor museum immunity. |
| `test_reward.py` | (1) Exact reward formula; (2) `passes_held` zeroes NPS/state park fees; (3) `user_override` precedence. |
| `test_corridors_and_regions.py` | (1) Generic US & Canada region detection (no hard-coded Western states); (2) State park (e.g., Valley of Fire) & multi-category OSM/Wikipedia classification; (3) `_SinglePOIEval` field descriptions and wow-score rubric prompt. |
| `test_feasibility.py` | (1) `12h/14h` & `22:00` limits; (2) Non-mandatory POI pruning; (3) `<= 75%` overlap & top-`K=3` pruning; (4) Route-mile ordering, Basecamp hub-and-spoke clustering, and under-filled vacation `refinement_suggestions`. |
