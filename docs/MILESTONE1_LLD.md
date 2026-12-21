# Milestone 1 — Low-Level Design (LLD)

**Scope:** Core Foundation + Phase 1 (`Intention → Candidate Loops → Historical Weather → Evaluated POIs → Scored & Feasible Paths + Interactive Map`)  
**Covers Steps:** 1 through 5 of `docs/AIVacationPlanner.md` + HITL Loop 1 (CLI-driven)  
**Parent Design:** [`docs/DESIGN.md`](./DESIGN.md) | [`docs/design-review.txt`](./design-review.txt)  
**Date:** December 20, 2026

---

## 1. Milestone 1 Goals & Exit Criteria

At the end of Milestone 1, running a single CLI command against your real August 2026 intent file (`Bothell, WA → Rocky Mountain NP + Arches NP`) will:

1. Parse free-form/bulleted intent into `01_intent.json`, preserving `raw_intent_text`, `unparsed_hints`, `passes_held`, and soft `preferred_places` vs. hard `mandatory_anchors`.
2. Route and generate **up to 12 candidate round-trip paths** (allowing up to **75% POI overlap** between paths) and discover candidate POIs (National Parks, State Parks, Natural Wonders, Museums, Architecture) along each corridor → `02_corridors_and_pois.json`.
3. Fetch **5-year historical weather normals** (Open-Meteo, zero-login) for **Early / Mid / Late August** per POI cluster and score weather suitability.
4. Evaluate POIs in **batched LLM calls** through the **3-tier budget-guarded OpenRouter gateway** → `03_evaluated_pois.json`.
5. Compute deterministic path rewards across weather sub-windows → `04_scored_paths.json`.
6. Support **HITL Loop 1** (editing `03_evaluated_pois.json` / `04_scored_paths.json` overrides or weights and re-running Steps 4–5 offline in < 2 seconds with zero LLM calls).
7. Run the deterministic day-packer (`<= 12h` standard, `<= 14h` max 2 stretch days, `<= 10 PM` hotel arrival, `< 9h` preferred / `<= 12h` max driving), eliminate bottom paths to carry forward the **top ~3 feasible paths** (configurable `top_k_paths`, default `3`), and record timestamped trajectories → `05_feasible_paths.json`.
8. Render an interactive **Folium HTML map** (`exports/phase1_loops.html`) and a readable **Markdown summary** (`exports/phase1_summary.md`) comparing the candidate loops and Early vs. Mid vs. Late August weather.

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
│       │   ├── intent.py                # TripIntent, PassesHeld, PreferredPlace, DrivingLimits
│       │   ├── weather.py               # WeatherWindowStats, POIWeatherProfile
│       │   ├── poi.py                   # RawPOI, EvaluatedPOI
│       │   └── path.py                  # CorridorLoop, ScoredPath, DayPlan, TrajectoryPoint, FeasiblePath
│       ├── llm/
│       │   ├── __init__.py
│       │   ├── router.py                # 3-tier OpenRouterClient (BudgetGuard + Fallback + RateLimiter)
│       │   ├── json_repair.py           # Fence stripping + 1-turn Pydantic error repair
│       │   └── prompts/
│       │       ├── intent_parser.md
│       │       └── poi_evaluator.md
│       ├── tools/
│       │   ├── __init__.py
│       │   ├── geocoding.py             # Nominatim geocoder (cached, 1 req/sec polite throttle)
│       │   ├── routing.py               # RoutingProvider protocol + OSRMProvider + GeoapifyProvider
│       │   ├── weather.py               # OpenMeteoClient (5-year daily archive + sub-window aggregator)
│       │   ├── nps.py                   # National Park Service API client (optional key, graceful fallback)
│       │   └── osm.py                   # Overpass API + Wikipedia summary enrichment
│       ├── agents/
│       │   ├── __init__.py
│       │   ├── intent_agent.py          # Step 1: Hybrid IntentParserAgent
│       │   └── poi_eval_agent.py        # Step 3: Batched POIEvaluatorAgent (10-15 POIs/call)
│       ├── engines/
│       │   ├── __init__.py
│       │   ├── corridors.py             # Step 2: Diverse round-trip loop generator + corridor POI filter
│       │   ├── reward.py                # Step 4: Deterministic RewardEngine + HITL override merger
│       │   └── feasibility.py           # Step 5: Deterministic Day-Packer + Trajectory Interpolator
│       ├── exporters/
│       │   ├── __init__.py
│       │   └── phase1_report.py         # Folium HTML map + Markdown comparison report
│       └── cli.py                       # Typer CLI commands (init, run-phase1, rescore, status, spend)
└── tests/
    ├── test_llm_router.py               # 3-tier fallback, budget cap enforcement, dynamic free discovery
    ├── test_weather.py                  # Open-Meteo aggregation & category suitability scoring
    ├── test_reward.py                   # Reward math, passes_held, preferred_places, user_override
    ├── test_feasibility.py              # 12h/14h stretch days, 10 PM cutoff, trajectory interpolation
    └── fixtures/
        └── sample_intent_aug2026.md     # Your exact Bothell -> RMNP + Arches intent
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

#### 2B. Diverse Loop Generation Algorithm (`engines/corridors.py`)
To avoid returning only a single direct out-and-back route:
1. Compute the **geographic bounding ellipse** containing `origin` and all `mandatory_anchors`, expanded by a configurable `corridor_buffer_miles` (default `150 mi`).
2. Load a curated + API-fetched set of **regional "magnet" hubs/parks** inside the ellipse:
   - All National Parks & major National Monuments from NPS API (or bundled static fallback JSON of all 63 US National Parks if `NPS_API_KEY` is not configured!).
   - All user `preferred_places`.
3. Order `mandatory_anchors` into a base loop (`Origin → Anchor A → Anchor B → Origin`) and also test the reverse orientation (`Origin → Anchor B → Anchor A → Origin`).
4. Generate **up to 12 candidate loop paths** (`max_candidate_paths = 12`, configurable) by pairing diverse outbound/return intermediate magnet waypoints and testing both loop orientations plus distinct side-stop combinations (e.g., for Bothell → RMNP + Arches):
   - *Direct Fast variants:* Shortest road loops via Boise/SLC ↔ Arches ↔ RMNP ↔ Wyoming/Idaho.
   - *Northern Parks variants:* Outbound/return via Yellowstone, Grand Teton, or Glacier extensions.
   - *Southern Utah & Idaho variants:* Adding Canyonlands, Dead Horse Point, Dinosaur NM, Craters of the Moon, or Shoshone Falls.
   - *Culture & Architecture Mix variants:* Anchoring major museum/architecture hubs (Salt Lake City, Denver, Boise) alongside the parks.
   - **Overlap & Feasibility Pre-Filter:** Allow up to **`75%` POI overlap** (Jaccard similarity `|A ∩ B| / |A ∪ B| <= 0.75`) between any two candidate paths so strong corridors can be compared with different stop combinations; deduplicate only if POI overlap exceeds `75%` or raw driving time alone exceeds `max_days * max_daily_hours * 0.75`.
5. For each surviving loop corridor, query **OSM Overpass API** + **NPS API** + **Wikipedia geosearch** along sampled corridor points (every ~50 miles, `25-mile` search radius) for POIs matching `intent.interests` (`national_park`, `state_park`, `natural_wonder`, `museum`, `architecture`).
6. Deduplicate POIs within `1 km` with fuzzy name matching, cap per-corridor raw candidates to the top ~35 POIs (ranked by Wikipedia pageviews/links + NPS designation + `preferred_places` match) to stay well within free LLM limits.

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

**Batching Strategy (Free-Model Friendly):**
- Group POIs into batches of **12 POIs per LLM call** (so ~45 unique POIs across all corridors = **only 4 LLM calls total**!).
- Each batch prompt includes:
  - POI name, category, state, NPS description / Wikipedia extract (truncated to ~250 chars), opening hours (if known), raw entry fee, and Early/Mid/Late August weather summary.
  - `intent.unparsed_hints` and `intent.interests`.
- Expected JSON output per POI:
  - `wow_score` (`1.0–10.0`), `wow_rationale` (1 sentence), `recommended_duration_hrs` (`0.5–12.0`), `best_time_of_day` (`morning | afternoon | any`), `estimated_entry_fee_usd`, `requires_advance_ticket`, `novelty_tag`.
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

**Algorithm (Greedy + Optional POI Pruning to Fit `max_days`):**
1. Start with ordered stops along loop $P$ (mandatory anchors locked; optional POIs ordered along the corridor polyline).
2. Simulate day-by-day packing starting Day 1 at `08:00`:
   - For each next stop $j$ with `drive_hrs` from current position and `visit_hrs`:
     - Check daily limits:
       - `day_drive_hrs + drive_hrs <= max_daily_hours` (`12.0h`).
       - `day_active_hrs + drive_hrs + visit_hrs <= current_day_limit` (`12.0h`, or `14.0h` if `stretch_days_used < max_stretch_days` and needed to reach a mandatory anchor or good overnight town).
       - `projected_finish_time <= 22:00` (`latest_hotel_arrival`).
       - Respect POI opening hours if known (if arriving after close, close out the day at nearest overnight town and visit at opening next morning).
     - If stop $j$ fits, add it to the current day and append interpolated `(timestamp, lat, lon)` waypoints along the driving polyline (every 30 minutes) into `day.trajectory` — **this powers Step 8 meal-time restaurant lookup in Milestone 2**.
     - If a single driving leg exceeds `max_daily_hours`, split the leg at an intermediate highway town (`<= 9.0h` preferred).
3. **If total packed days > `intent.date_window.max_days`:**
   - Iteratively drop the lowest `poi_value / (visit_hrs + detour_drive_hrs)` **non-mandatory** POI and re-pack until `total_days <= max_days` (or mark path `infeasible` if even mandatory anchors alone exceed `max_days`).
4. **Top-K Phase Pruning (Default `K = 3`):**
   - Among all feasible paths (up to 12 candidates), sort descending by `Reward(P, best_weather_window)`, eliminate the bottom paths, and mark the **top `K` (default `3`, configurable via `--top-k` / `top_k_paths`)** paths with `selected_for_phase2 = True` (keeping all feasible paths in `05_feasible_paths.json` for transparency and HITL review).

---

## 7. CLI Interface for Milestone 1 (`cli.py`)

```bash
# 1. Initialize a trip workspace from your trip intent file
uv run vplan init --trip-id mytrip --intent mytrip_intent.md

# 2. Run Phase 1 end-to-end (Steps 1-5 + HTML map + Markdown report)
uv run vplan run-phase1 --trip-id mytrip

# 3. HITL Loop 1: After editing user_override in 03_evaluated_pois.json or weights in 01_intent.json,
#    re-run Steps 4-5 offline (zero LLM calls, <2 seconds)
uv run vplan rescore --trip-id mytrip --top-k 3

# 4. Inspect cumulative OpenRouter spend & model fallback stats
uv run vplan spend --trip-id mytrip
```

---

## 8. Verification & Test Plan (`tests/`)

Before declaring Milestone 1 complete, all unit tests must pass offline (using `respx` HTTP mocks):

| Test Suite | What It Verifies |
| :--- | :--- |
| `test_llm_router.py` | (1) Tier 1 paid model executes while under `max_budget_usd` and stops the instant cumulative spend hits the cap; (2) Seamless fallback to Tier 2 `primary_free_model`; (3) On `429` from Tier 2, queries `/api/v1/models` and falls back to Tier 3 dynamic free model; (4) Cooldown circuit-breaker skips rate-limited models; (5) JSON fence stripping & 1-turn Pydantic repair works; (6) Cache hit bypasses network and logs $0 spend. |
| `test_weather.py` | (1) Open-Meteo 5-year daily archive aggregates accurately into Early/Mid/Late August stats; (2) Outdoor desert park penalized for `>= 95°F` heat while indoor museum stays `>= 0.90`. |
| `test_reward.py` | (1) Exact reward formula matches `(wow * duration * novelty * pref_boost * weather) - drive_hrs`; (2) `passes_held` zeroes NPS/state park fees; (3) `user_override` takes precedence and survives re-merges. |
| `test_feasibility.py` | (1) Never exceeds `12h` normal / `14h` on max `2` stretch days; (2) Never arrives at hotel after `22:00`; (3) Prunes lowest-value non-mandatory POIs to fit `max_days`; (4) Produces valid `(timestamp, lat, lon)` trajectory points; (5) Enforces `<= 75%` POI overlap across up to 12 candidate paths and eliminates bottom paths to select top `K` (default `3`) feasible paths. |
| **End-to-End Dry Run** | Run `vplan run-phase1` on your real **August 2026 Bothell → RMNP + Arches** intent and inspect `exports/phase1_loops.html` and `exports/phase1_summary.md`. |
