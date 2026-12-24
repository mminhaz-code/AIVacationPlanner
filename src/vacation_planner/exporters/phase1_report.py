"""Phase 1 Exporters: interactive Folium HTML map + Markdown comparison summary."""

from __future__ import annotations

from pathlib import Path

import folium

from vacation_planner.models.advice import PhaseAdvice
from vacation_planner.models.intent import TripIntent
from vacation_planner.models.path import FeasiblePath
from vacation_planner.models.poi import EvaluatedPOI

PATH_COLORS = [
    "#1f77b4",
    "#d62728",
    "#2ca02c",
    "#9467bd",
    "#ff7f0e",
    "#17becf",
    "#e377c2",
    "#8c564b",
    "#bcbd22",
    "#393b79",
    "#637939",
    "#843c39",
]


def render_phase1_map(
    *,
    intent: TripIntent,
    feasible_paths: list[FeasiblePath],
    evaluated_pois: list[EvaluatedPOI],
    output_path: Path,
) -> Path:
    """Render all feasible loops and POIs onto a toggleable Folium Leaflet HTML map."""
    assert intent.origin.geo is not None
    pois_by_id = {p.poi_id: p for p in evaluated_pois}

    fmap = folium.Map(
        location=[intent.origin.geo.lat, intent.origin.geo.lon],
        zoom_start=5,
        tiles=None,
    )
    folium.TileLayer(
        tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}",
        attr="Tiles &copy; Esri",
        name="Esri Street Map (Default)",
        show=True,
    ).add_to(fmap)
    folium.TileLayer(
        tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Topo_Map/MapServer/tile/{z}/{y}/{x}",
        attr="Tiles &copy; Esri",
        name="Esri World Topo (Parks & Terrain)",
        show=False,
    ).add_to(fmap)
    folium.TileLayer(
        tiles="https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
        attr="Tiles &copy; Esri",
        name="Esri Satellite",
        show=False,
    ).add_to(fmap)

    folium.Marker(
        location=[intent.origin.geo.lat, intent.origin.geo.lon],
        popup=f"<b>Origin:</b> {intent.origin.name}",
        tooltip=f"Origin: {intent.origin.name}",
        icon=folium.Icon(color="black", icon="home"),
    ).add_to(fmap)

    for idx, fp in enumerate(feasible_paths):
        color = PATH_COLORS[idx % len(PATH_COLORS)]
        badge = " [TOP]" if fp.selected_for_phase2 else ""
        status = f"Rank #{fp.rank}" if fp.is_feasible else "Infeasible"
        layer_name = f"{status}{badge}: {fp.name} ({fp.total_days}d, R={fp.best_reward:.1f})"
        fg = folium.FeatureGroup(name=layer_name, show=fp.selected_for_phase2)

        if fp.polyline:
            folium.PolyLine(
                locations=fp.polyline,
                color=color,
                weight=4 if fp.selected_for_phase2 else 2,
                opacity=0.85 if fp.selected_for_phase2 else 0.45,
                tooltip=layer_name,
            ).add_to(fg)

        for pid in fp.included_poi_ids:
            poi = pois_by_id.get(pid)
            if not poi:
                continue
            wx_str = ""
            if poi.weather_profile and fp.best_weather_window in poi.weather_profile.windows:
                w = poi.weather_profile.windows[fp.best_weather_window]
                wx_str = f"<br>Weather ({fp.best_weather_window}): {w.avg_high_f:.0f}°F/{w.avg_low_f:.0f}°F (score {w.suitability_score})"
            popup_html = (
                f"<b>{poi.name}</b> ({poi.category})<br>"
                f"Wow: {poi.effective_wow()}/10 | Visit: {poi.effective_duration()}h<br>"
                f"Fee: ${poi.effective_fee_usd:.0f} (list ${poi.list_entry_fee_usd:.0f})"
                f"{wx_str}<br>{poi.wow_rationale}"
            )
            folium.CircleMarker(
                location=[poi.geo.lat, poi.geo.lon],
                radius=8 if poi.is_mandatory else 5,
                color=color,
                fill=True,
                fill_opacity=0.9 if poi.is_mandatory else 0.7,
                popup=folium.Popup(popup_html, max_width=320),
                tooltip=f"{poi.name} (Wow {poi.effective_wow()})",
            ).add_to(fg)

        fg.add_to(fmap)

    folium.LayerControl(collapsed=False).add_to(fmap)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fmap.save(str(output_path))
    return output_path


def render_phase1_markdown(
    *,
    intent: TripIntent,
    feasible_paths: list[FeasiblePath],
    evaluated_pois: list[EvaluatedPOI],
    output_path: Path,
    advice: PhaseAdvice | None = None,
) -> Path:
    """Write a readable Markdown summary comparing candidate paths and weather windows."""
    pois_by_id = {p.poi_id: p for p in evaluated_pois}
    windows = [w.label for w in intent.weather_sub_windows]

    lines: list[str] = [
        f"# Phase 1 Path Proposals — `{intent.trip_id}`",
        "",
        f"- **Origin:** {intent.origin.name}",
        f"- **Date Window:** {intent.date_window.start_earliest} to {intent.date_window.end_latest} "
        f"(prefer {intent.date_window.preferred_days}d, max {intent.date_window.max_days}d)",
        f"- **Mandatory Anchors:** {', '.join(a.name for a in intent.mandatory_anchors)}",
        f"- **Passes Held:** America the Beautiful = `{intent.passes_held.america_the_beautiful}`, "
        f"State Passes = `{intent.passes_held.state_park_passes}`",
        "",
        "## Candidate Paths Comparison",
        "",
    ]

    wx_headers = " | ".join(f"Reward ({w})" for w in windows)
    lines.append(
        f"| Rank | Phase 2? | Path | Days | Drive (h) | Visit (h) | Fees ($) | Best Window | {wx_headers} |"
    )
    lines.append(
        "| :--- | :--- | :--- | :---: | :---: | :---: | :---: | :---: | "
        + " | ".join(":---:" for _ in windows)
        + " |"
    )

    for fp in feasible_paths:
        rank_s = f"#{fp.rank}" if fp.rank else "Infeasible"
        sel_s = "YES" if fp.selected_for_phase2 else "No"
        wx_vals = " | ".join(f"{fp.reward_by_window.get(w, 0.0):.1f}" for w in windows)
        lines.append(
            f"| {rank_s} | {sel_s} | {fp.name} | {fp.total_days} | {fp.total_drive_hours:.1f} | "
            f"{fp.total_visit_hours:.1f} | ${fp.effective_entry_fees_usd:.0f} | {fp.best_weather_window} | {wx_vals} |"
        )

    lines.extend(["", "## Selected Top Paths — Day-by-Day Outline", ""])
    for fp in [p for p in feasible_paths if p.selected_for_phase2]:
        lines.append(
            f"### #{fp.rank} {fp.name} ({fp.total_days} days, Best Window: `{fp.best_weather_window}`, Reward: `{fp.best_reward:.1f}`)"
        )
        for day in fp.days:
            stop_names = ", ".join(f"{s.name} ({s.visit_hours}h)" for s in day.stops) or "Transit"
            tags: list[str] = []
            if day.is_stretch_day:
                tags.append("stretch day")
            if day.basecamp_hub:
                tags.append(f"basecamp: {day.basecamp_hub}")
            tag_str = f" *({'; '.join(tags)})*" if tags else ""
            rest_str = f", Rest {day.rest_stop_hours}h" if day.rest_stop_hours > 0 else ""
            lines.append(
                f"- **Day {day.day_number}** ({day.start_time}–{day.end_time}{tag_str}): "
                f"Drive {day.drive_hours}h{rest_str}, Visit {day.visit_hours}h — {stop_names} → Overnight: {day.overnight_label}"
            )
            if day.weather_backups:
                b_str = "; ".join(
                    f"{b.name} ({b.category}, {b.drive_minutes_from_basecamp:.0f}m, {b.trigger_reason})"
                    for b in day.weather_backups
                )
                lines.append(f"  - *Plan B (weather backups):* {b_str}")
        if fp.is_underfilled and fp.refinement_suggestions:
            lines.append("")
            lines.append("> **Under-Filled Trip Suggestions (Next Refinement Round):**")
            for sug in fp.refinement_suggestions:
                lines.append(f"> - {sug}")
        lines.append("")

    if advice is not None:
        lines.extend([
            "## End-of-Phase Summary & Advice",
            "",
            f"**Takeaway:** {advice.headline}",
            "",
        ])
        if advice.key_tradeoffs:
            lines.append("### Key Trade-offs")
            for item in advice.key_tradeoffs:
                lines.append(f"- {item}")
            lines.append("")
        if advice.intent_improvement_tips:
            lines.append("### Intent Improvement Tips (for Round 2)")
            for tip in advice.intent_improvement_tips:
                lines.append(f"- {tip}")
            lines.append("")
        if advice.practical_travel_warnings:
            lines.append("### Practical Travel Warnings")
            for warn in advice.practical_travel_warnings:
                lines.append(f"- {warn}")
            lines.append("")
        if advice.recommended_next_step:
            lines.append(f"**Recommended Next Step:** `{advice.recommended_next_step}`")
            lines.append("")

    if intent.unparsed_hints:
        lines.extend(["## Preserved Intent Hints", ""])
        for h in intent.unparsed_hints:
            lines.append(f"- {h}")
        lines.append("")

    lines.extend(["## Top Evaluated POIs (Edit `user_override` in `03_evaluated_pois.json` for HITL)", ""])
    lines.append("| POI | Category | Wow | Visit (h) | Net Fee | Weather Advisory |")
    lines.append("| :--- | :--- | :---: | :---: | :---: | :--- |")
    for p in sorted(evaluated_pois, key=lambda x: x.effective_wow(), reverse=True)[:25]:
        lines.append(
            f"| {p.name} | {p.category} | {p.effective_wow():.1f} | {p.effective_duration():.1f} | "
            f"${p.effective_fee_usd:.0f} | {p.weather_advisory} |"
        )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")
    return output_path


def export_phase1_artifacts(
    *,
    intent: TripIntent,
    feasible_paths: list[FeasiblePath],
    evaluated_pois: list[EvaluatedPOI],
    exports_dir: Path,
    advice: PhaseAdvice | None = None,
) -> tuple[Path, Path]:
    """Generate both exports/phase1_loops.html and exports/phase1_summary.md."""
    map_path = render_phase1_map(
        intent=intent,
        feasible_paths=feasible_paths,
        evaluated_pois=evaluated_pois,
        output_path=exports_dir / "phase1_loops.html",
    )
    md_path = render_phase1_markdown(
        intent=intent,
        feasible_paths=feasible_paths,
        evaluated_pois=evaluated_pois,
        output_path=exports_dir / "phase1_summary.md",
        advice=advice,
    )
    return map_path, md_path
