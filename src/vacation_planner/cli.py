"""Typer CLI entry point for AI Vacation Planner (Milestone 1)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from vacation_planner.agents.intent_agent import IntentParserAgent
from vacation_planner.agents.intent_curator import IntentCuratorAgent
from vacation_planner.agents.phase_advisor import PhaseAdvisorAgent
from vacation_planner.agents.poi_eval_agent import POIEvaluatorAgent
from vacation_planner.config import load_settings
from vacation_planner.engines.corridors import CorridorGenerator
from vacation_planner.engines.feasibility import FeasibilitySolver
from vacation_planner.engines.reward import RewardEngine
from vacation_planner.exporters.phase1_report import export_phase1_artifacts
from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.logging_setup import setup_logging
from vacation_planner.models.advice import CuratedIntent, PhaseAdvice
from vacation_planner.models.intent import PlaceTarget, TripIntent
from vacation_planner.models.path import CorridorDiscoveryOutput
from vacation_planner.models.poi import EvaluatedPOI
from vacation_planner.storage.sqlite_store import SQLiteStore
from vacation_planner.storage.workspace import TripWorkspace
from vacation_planner.tools.geocoding import NominatimGeocoder
from vacation_planner.tools.nps import NPSClient
from vacation_planner.tools.osm import OSMDiscoveryClient
from vacation_planner.tools.routing import GeoapifyProvider, OSRMProvider, RoutingProvider
from vacation_planner.tools.weather import OpenMeteoClient

app = typer.Typer(
    name="vplan",
    help="AI Vacation Planner — Hybrid neuro-symbolic road-trip planner.",
    no_args_is_help=True,
)
console = Console()
logger = logging.getLogger("vacation_planner.cli")


@app.callback()
def _init_logging() -> None:
    """Initialize rotating file logging (cache/planner.log) and exception hook for every CLI invocation."""
    settings = load_settings()
    log_path = setup_logging(settings.cache_db_path.parent / "planner.log")
    orig_hook = sys.excepthook

    def _log_unhandled(exc_type, exc_value, exc_tb):
        logger.critical("Unhandled CLI exception", exc_info=(exc_type, exc_value, exc_tb))
        console.print(f"[dim]Detailed API & error log written to: {log_path}[/dim]")
        orig_hook(exc_type, exc_value, exc_tb)

    sys.excepthook = _log_unhandled


def _build_routing(settings, store: SQLiteStore) -> RoutingProvider:
    if settings.geoapify_api_key:
        return GeoapifyProvider(store=store, api_key=settings.geoapify_api_key)
    return OSRMProvider(store=store, base_url=settings.osrm_base_url)


@app.command()
def init(
    trip_id: str = typer.Option(..., "--trip-id", help="Short identifier for this trip (e.g., mytrip)."),
    intent: Path = typer.Option(..., "--intent", exists=True, readable=True, help="Path to your trip intent file."),
) -> None:
    """Initialize a trip workspace from a raw intent text/markdown file."""
    settings = load_settings()
    ws = TripWorkspace(settings.trips_dir, trip_id)
    raw_text = intent.read_text(encoding="utf-8")
    target = ws.write_text(TripWorkspace.STAGE_RAW_INTENT, raw_text)
    console.print(f"[green]Initialized trip workspace:[/green] {ws.trip_dir}")
    console.print(f"Saved raw intent to: {target}")
    console.print(f"Next: run [bold]vplan curate --trip-id {trip_id}[/bold] (Phase 0) or [bold]vplan run-phase1 --trip-id {trip_id}[/bold].")


@app.command()
def curate(
    trip_id: str = typer.Option(..., "--trip-id", help="Trip workspace ID."),
    addendum: Optional[str] = typer.Option(None, "--addendum", help="Inline revision or additional instruction to merge into the curated intent."),
    addendum_file: Optional[Path] = typer.Option(None, "--addendum-file", exists=True, readable=True, help="Path to a text/markdown addendum file to merge."),
) -> None:
    """Phase 0: Iteratively curate & paraphrase raw intent (plus optional addendums) before Phase 1."""
    settings = load_settings()
    ws = TripWorkspace(settings.trips_dir, trip_id)
    if not ws.exists(TripWorkspace.STAGE_RAW_INTENT):
        console.print(f"[red]Trip '{trip_id}' not initialized.[/red] Run vplan init first.")
        raise typer.Exit(code=1)

    combined_addendum_parts: list[str] = []
    if addendum and addendum.strip():
        combined_addendum_parts.append(addendum.strip())
    if addendum_file is not None:
        combined_addendum_parts.append(addendum_file.read_text(encoding="utf-8").strip())
    combined_addendum = "\n\n".join(combined_addendum_parts) if combined_addendum_parts else None

    store = SQLiteStore(settings.cache_db_path)
    try:
        gateway = OpenRouterGateway(
            settings=settings.llm,
            store=store,
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
        )
        geocoder = NominatimGeocoder(store=store)
        nps_client = NPSClient(store=store, api_key=settings.nps_api_key)
        previous = (
            ws.load_model(TripWorkspace.STAGE_CURATED_INTENT_JSON, CuratedIntent)
            if ws.exists(TripWorkspace.STAGE_CURATED_INTENT_JSON)
            else None
        )
        raw_text = ws.read_text(TripWorkspace.STAGE_RAW_INTENT)
        console.print("[cyan]Phase 0:[/cyan] Curating and paraphrasing trip intent via OpenRouter ...")
        curated = IntentCuratorAgent(gateway, geocoder, nps_client).curate(
            trip_id=trip_id,
            raw_intent_text=raw_text,
            previous=previous,
            addendum=combined_addendum,
        )
        ws.save_model(TripWorkspace.STAGE_CURATED_INTENT_JSON, curated)
        md_path = ws.write_text(TripWorkspace.STAGE_CURATED_INTENT_MD, curated.paraphrased_intent_markdown)
        console.print(Panel(curated.paraphrased_intent_markdown, title=f"Curated Intent v{curated.curator_version} ({trip_id})", border_style="cyan"))
        if curated.ambiguities_and_questions:
            console.print("[yellow]Clarifying questions before Phase 1:[/yellow]")
            for q in curated.ambiguities_and_questions:
                console.print(f"  - {q}")
        console.print(f"[green]Saved curated intent:[/green] {md_path}")
        console.print(
            f"Re-run [bold]vplan curate --trip-id {trip_id} --addendum \"...\"[/bold] to iterate, "
            f"or [bold]vplan run-phase1 --trip-id {trip_id} --force-reparse[/bold] when satisfied."
        )
    finally:
        store.close()


@app.command("run-phase1")
def run_phase1(
    trip_id: str = typer.Option(..., "--trip-id", help="Trip workspace ID."),
    top_k: Optional[int] = typer.Option(None, "--top-k", help="Number of top feasible paths to carry to Phase 2."),
    skip_osm: bool = typer.Option(False, "--skip-osm", help="Skip live OSM Overpass queries (use NPS + curated POIs only)."),
    force: bool = typer.Option(False, "--force", help="Redo the entire Phase 1 pipeline (Steps 1-5) from scratch, ignoring saved checkpoints."),
    force_reparse: bool = typer.Option(False, "--force-reparse", help="Re-run Step 1 only even if 01_intent.json exists."),
    skip_curate: bool = typer.Option(False, "--skip-curate", help="Skip automatic Phase 0 curation if 00_curated_intent.json is absent."),
) -> None:
    """Run Phase 1 end-to-end (Steps 1-5 + End-of-Phase Advice) with automatic checkpoint/resume."""
    settings = load_settings()
    ws = TripWorkspace(settings.trips_dir, trip_id)
    if not ws.exists(TripWorkspace.STAGE_RAW_INTENT):
        console.print(
            f"[red]Trip '{trip_id}' not initialized.[/red] Run: "
            f"uv run vplan init --trip-id {trip_id} --intent <your_intent.md>"
        )
        raise typer.Exit(code=1)

    store = SQLiteStore(settings.cache_db_path)
    try:
        gateway = OpenRouterGateway(
            settings=settings.llm,
            store=store,
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
        )
        geocoder = NominatimGeocoder(store=store)
        nps_client = NPSClient(store=store, api_key=settings.nps_api_key)
        osm_client = OSMDiscoveryClient(store=store)
        weather_client = OpenMeteoClient(store=store, years=settings.phase1.weather_years)
        routing = _build_routing(settings, store)

        # Phase 0: Load existing curated intent or auto-curate unless --skip-curate
        curated: CuratedIntent | None = None
        if ws.exists(TripWorkspace.STAGE_CURATED_INTENT_JSON):
            curated = ws.load_model(TripWorkspace.STAGE_CURATED_INTENT_JSON, CuratedIntent)
            console.print(f"[cyan]Phase 0:[/cyan] Using curated intent v{curated.curator_version}.")
        elif not skip_curate and (force or force_reparse or not ws.exists(TripWorkspace.STAGE_INTENT)):
            console.print("[cyan]Phase 0:[/cyan] Auto-curating raw intent before Phase 1 ...")
            raw_text = ws.read_text(TripWorkspace.STAGE_RAW_INTENT)
            curated = IntentCuratorAgent(gateway, geocoder, nps_client).curate(
                trip_id=trip_id,
                raw_intent_text=raw_text,
            )
            ws.save_model(TripWorkspace.STAGE_CURATED_INTENT_JSON, curated)
            ws.write_text(TripWorkspace.STAGE_CURATED_INTENT_MD, curated.paraphrased_intent_markdown)

        # Step 1: Hybrid Intent Parsing (resumes from 01_intent.json unless --force or --force-reparse)
        if ws.exists(TripWorkspace.STAGE_INTENT) and not (force or force_reparse):
            console.print("[cyan]Step 1:[/cyan] Resuming from existing 01_intent.json ...")
            trip_intent = ws.load_model(TripWorkspace.STAGE_INTENT, TripIntent)
        else:
            console.print("[cyan]Step 1:[/cyan] Parsing intent into structured TripIntent via OpenRouter ...")
            raw_text = ws.read_text(TripWorkspace.STAGE_RAW_INTENT)
            trip_intent = IntentParserAgent(
                gateway,
                geocoder,
                nps_client,
                default_max_poi_to_hotel_drive_minutes=settings.phase1.max_poi_to_hotel_drive_minutes,
            ).parse(
                trip_id,
                raw_text,
                curated=curated,
            )
            ws.save_model(TripWorkspace.STAGE_INTENT, trip_intent)

        # Step 2: Route-First Corridor Generation + Multi-Category POI Discovery + Historical Weather
        if ws.exists(TripWorkspace.STAGE_CORRIDORS) and not force:
            console.print("[cyan]Step 2:[/cyan] Resuming from existing 02_corridors.json ...")
            discovery = ws.load_model(TripWorkspace.STAGE_CORRIDORS, CorridorDiscoveryOutput)
            console.print(
                f"  Loaded {len(discovery.corridors)} candidate loops and {len(discovery.pois)} unique POIs."
            )
        else:
            console.print(
                f"[cyan]Step 2 (Round {trip_intent.iteration_round}):[/cyan] Routing highway alternatives, "
                f"building up to {settings.phase1.max_candidate_paths} candidate loops "
                f"(<= {int(settings.phase1.max_poi_overlap * 100)}% POI overlap) & fetching historical weather ..."
            )
            discovery = CorridorGenerator(
                routing=routing,
                nps_client=nps_client,
                osm_client=osm_client,
                weather_client=weather_client,
                settings=settings.phase1,
            ).generate(trip_intent, query_osm=not skip_osm)
            ws.save_model(TripWorkspace.STAGE_CORRIDORS, discovery)
            console.print(
                f"  Found {len(discovery.corridors)} candidate loops and {len(discovery.pois)} unique POIs."
            )

        # Step 3: Batched POI Evaluation (incremental checkpointing after every batch; resumes unless --force)
        existing_evals = (
            ws.load_list(TripWorkspace.STAGE_EVALUATED_POIS, EvaluatedPOI)
            if ws.exists(TripWorkspace.STAGE_EVALUATED_POIS)
            else None
        )
        already_done = (
            len({p.poi_id for p in existing_evals} & {p.poi_id for p in discovery.pois})
            if (existing_evals and not force)
            else 0
        )
        total_pois = len(discovery.pois)
        if already_done >= total_pois and total_pois > 0 and not force:
            console.print(
                f"[cyan]Step 3:[/cyan] Resuming from existing 03_evaluated_pois.json ({already_done}/{total_pois} POIs complete) ..."
            )
        elif already_done > 0 and not force:
            console.print(
                f"[cyan]Step 3:[/cyan] Resuming POI evaluation ({already_done}/{total_pois} already saved, "
                f"{total_pois - already_done} remaining) ..."
            )
        else:
            console.print(
                f"[cyan]Step 3:[/cyan] Evaluating {total_pois} POIs in batches of {settings.phase1.poi_eval_batch_size} via OpenRouter ..."
            )

        def _checkpoint_poi_batch(partial: list[EvaluatedPOI], done_count: int, total_count: int) -> None:
            ws.save_list(TripWorkspace.STAGE_EVALUATED_POIS, partial)
            console.print(f"  [dim]Checkpoint saved: {done_count}/{total_count} POIs evaluated.[/dim]")

        evaluated_pois = POIEvaluatorAgent(
            gateway=gateway, batch_size=settings.phase1.poi_eval_batch_size
        ).evaluate_all(
            discovery.pois,
            trip_intent,
            existing_evaluated=existing_evals,
            resume=not force,
            on_batch_complete=_checkpoint_poi_batch,
        )
        ws.save_list(TripWorkspace.STAGE_EVALUATED_POIS, evaluated_pois)

        # Step 4 & 5: Reward Scoring + Feasibility Day-Packing + Top-K Pruning + End-of-Phase Advice
        k_keep = top_k if top_k is not None else settings.phase1.top_k_paths
        _run_steps_4_and_5(ws, trip_intent, discovery, evaluated_pois, k_keep, gateway=gateway, allow_llm_advice=True)
    finally:
        store.close()


@app.command()
def refine(
    trip_id: str = typer.Option(..., "--trip-id", help="Trip workspace ID."),
    radius_miles: Optional[float] = typer.Option(None, "--radius-miles", help="Expand corridor POI search radius (miles)."),
    shorten_days: Optional[int] = typer.Option(None, "--shorten-days", help="Update preferred_days / max_days for a shorter trip."),
    add_preferred: Optional[str] = typer.Option(None, "--add-preferred", help="Add a preferred detour park or city for the next round."),
    top_k: Optional[int] = typer.Option(None, "--top-k", help="Number of top feasible paths to carry to Phase 2."),
    skip_osm: bool = typer.Option(False, "--skip-osm", help="Skip live OSM Overpass queries."),
) -> None:
    """
    Start a subsequent planning round (Round N+1) with updated intent parameters
    (e.g., after an under-filled schedule suggests widening search radius or shortening days).
    """
    settings = load_settings()
    ws = TripWorkspace(settings.trips_dir, trip_id)
    if not ws.exists(TripWorkspace.STAGE_INTENT):
        console.print(f"[red]No 01_intent.json found for '{trip_id}'. Run run-phase1 first.[/red]")
        raise typer.Exit(code=1)

    trip_intent = ws.load_model(TripWorkspace.STAGE_INTENT, TripIntent)
    changes: list[str] = []

    if radius_miles is not None:
        trip_intent.corridor_search_radius_miles = radius_miles
        changes.append(f"corridor_search_radius_miles={radius_miles}")
    if shorten_days is not None:
        trip_intent.date_window.preferred_days = shorten_days
        trip_intent.date_window.max_days = max(shorten_days, min(trip_intent.date_window.max_days, shorten_days + 1))
        changes.append(f"preferred_days={shorten_days}")
    if add_preferred:
        store = SQLiteStore(settings.cache_db_path)
        try:
            geocoder = NominatimGeocoder(store=store)
            nps_client = NPSClient(store=store, api_key=settings.nps_api_key)
            target = PlaceTarget(name=add_preferred, priority_boost=1.25)
            curated = nps_client.find_curated_by_name(add_preferred)
            if curated:
                target.geo = curated.geo
                target.state_code = curated.state_code
                target.category = curated.category
            else:
                geo_res = geocoder.geocode(add_preferred)
                if geo_res:
                    target.geo, target.state_code = geo_res
            trip_intent.preferred_places.append(target)
            changes.append(f"added preferred_place='{add_preferred}'")
        finally:
            store.close()

    if not changes:
        console.print("[yellow]No refinement flags provided. Specify --radius-miles, --shorten-days, or --add-preferred.[/yellow]")
        raise typer.Exit(code=1)

    trip_intent.iteration_round += 1
    trip_intent.refinement_history.append(f"Round {trip_intent.iteration_round}: " + ", ".join(changes))
    ws.save_model(TripWorkspace.STAGE_INTENT, trip_intent)
    # Invalidate cached corridors so Step 2 regenerates routes/POIs with the refined parameters,
    # while Step 3 still resumes any already-evaluated POIs.
    corridors_path = ws.path_for(TripWorkspace.STAGE_CORRIDORS)
    if corridors_path.exists():
        corridors_path.unlink()
    console.print(
        f"[green]Updated intent for Round {trip_intent.iteration_round}:[/green] {', '.join(changes)}"
    )
    run_phase1(trip_id=trip_id, top_k=top_k, skip_osm=skip_osm, force=False, force_reparse=False)


@app.command()
def rescore(
    trip_id: str = typer.Option(..., "--trip-id", help="Trip workspace ID."),
    top_k: Optional[int] = typer.Option(None, "--top-k", help="Number of top feasible paths to carry to Phase 2."),
) -> None:
    """HITL Loop 1: Re-run Steps 4-5 offline after editing 01_intent.json or 03_evaluated_pois.json."""
    settings = load_settings()
    ws = TripWorkspace(settings.trips_dir, trip_id)
    trip_intent = ws.load_model(TripWorkspace.STAGE_INTENT, TripIntent)
    discovery = ws.load_model(TripWorkspace.STAGE_CORRIDORS, CorridorDiscoveryOutput)
    evaluated_pois = ws.load_list(TripWorkspace.STAGE_EVALUATED_POIS, EvaluatedPOI)
    k_keep = top_k if top_k is not None else settings.phase1.top_k_paths
    _run_steps_4_and_5(ws, trip_intent, discovery, evaluated_pois, k_keep, gateway=None, allow_llm_advice=False)


def _run_steps_4_and_5(
    ws: TripWorkspace,
    trip_intent: TripIntent,
    discovery: CorridorDiscoveryOutput,
    evaluated_pois: list[EvaluatedPOI],
    top_k: int,
    gateway: OpenRouterGateway | None = None,
    allow_llm_advice: bool = False,
) -> None:
    console.print("[cyan]Step 4:[/cyan] Computing path rewards across weather sub-windows ...")
    reward_engine = RewardEngine()
    scored = reward_engine.score_all(discovery.corridors, evaluated_pois, trip_intent)
    ws.save_list(TripWorkspace.STAGE_SCORED_PATHS, scored)

    console.print(f"[cyan]Step 5:[/cyan] Packing days (route-ordered + basecamp hubs) & selecting top {top_k} feasible paths ...")
    feasible = FeasibilitySolver(reward_engine).solve_all(
        corridors=discovery.corridors,
        scored_paths=scored,
        evaluated_pois=evaluated_pois,
        intent=trip_intent,
        top_k=top_k,
    )
    ws.save_list(TripWorkspace.STAGE_FEASIBLE_PATHS, feasible)

    console.print("[cyan]Phase 1 Advisor:[/cyan] Generating summarized guidance for next-round refinement ...")
    advice: PhaseAdvice = PhaseAdvisorAgent(gateway=gateway).advise_phase1(
        intent=trip_intent,
        feasible_paths=feasible,
        evaluated_pois=evaluated_pois,
        allow_llm=allow_llm_advice,
    )
    ws.save_model(TripWorkspace.STAGE_PHASE1_ADVICE, advice)

    map_path, md_path = export_phase1_artifacts(
        intent=trip_intent,
        feasible_paths=feasible,
        evaluated_pois=evaluated_pois,
        exports_dir=ws.exports_dir,
        advice=advice,
    )

    table = Table(title=f"Phase 1 Proposals — {trip_intent.trip_id} (Round {trip_intent.iteration_round})")
    table.add_column("Rank", justify="center")
    table.add_column("Phase 2", justify="center")
    table.add_column("Path")
    table.add_column("Days", justify="right")
    table.add_column("Drive (h)", justify="right")
    table.add_column("Visit (h)", justify="right")
    table.add_column("Best Window", justify="center")
    table.add_column("Reward", justify="right")

    for fp in feasible:
        table.add_row(
            f"#{fp.rank}" if fp.rank else "X",
            "[green]YES[/green]" if fp.selected_for_phase2 else "No",
            fp.name,
            str(fp.total_days),
            f"{fp.total_drive_hours:.1f}",
            f"{fp.total_visit_hours:.1f}",
            fp.best_weather_window,
            f"{fp.best_reward:.1f}",
        )
    console.print(table)

    advice_lines = [f"[bold]{advice.headline}[/bold]"]
    if advice.key_tradeoffs:
        advice_lines.append("\n[cyan]Key Trade-offs:[/cyan]")
        advice_lines.extend(f"  • {t}" for t in advice.key_tradeoffs)
    if advice.intent_improvement_tips:
        advice_lines.append("\n[yellow]Intent Improvement Tips (Round 2):[/yellow]")
        advice_lines.extend(f"  • {t}" for t in advice.intent_improvement_tips)
    if advice.practical_travel_warnings:
        advice_lines.append("\n[magenta]Travel Warnings:[/magenta]")
        advice_lines.extend(f"  • {w}" for w in advice.practical_travel_warnings)
    if advice.recommended_next_step:
        advice_lines.append(f"\n[green]Recommended Next Step:[/green] {advice.recommended_next_step}")
    console.print(Panel("\n".join(advice_lines), title="End-of-Phase 1 Advice", border_style="green"))

    console.print(f"[green]Map exported:[/green] {map_path}")
    console.print(f"[green]Summary exported:[/green] {md_path}")


@app.command()
def spend(
    trip_id: Optional[str] = typer.Option(None, "--trip-id", help="Optional trip ID filter."),
) -> None:
    """Display cumulative OpenRouter spend and model tier usage from SQLite."""
    settings = load_settings()
    store = SQLiteStore(settings.cache_db_path)
    try:
        rows = store.get_usage_summary(trip_id=trip_id)
        total_usd = store.get_total_spend_usd(trip_id=trip_id)
        table = Table(title=f"OpenRouter Usage Ledger ({trip_id or 'ALL TRIPS'})")
        table.add_column("Tier")
        table.add_column("Model")
        table.add_column("Status")
        table.add_column("Calls", justify="right")
        table.add_column("Prompt Tok", justify="right")
        table.add_column("Comp Tok", justify="right")
        table.add_column("Cost ($)", justify="right")
        for r in rows:
            table.add_row(
                str(r["tier"]),
                str(r["model_id"]),
                str(r["status"]),
                str(r["calls"]),
                str(r["prompt_tokens"] or 0),
                str(r["completion_tokens"] or 0),
                f"${float(r['cost_usd'] or 0.0):.4f}",
            )
        console.print(table)
        console.print(
            f"Total spend: [bold]${total_usd:.4f}[/bold] / "
            f"Configured paid cap: [bold]${settings.llm.max_budget_usd:.2f}[/bold]"
        )
    finally:
        store.close()


if __name__ == "__main__":
    app()
