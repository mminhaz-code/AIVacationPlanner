"""Phase 0: IntentCuratorAgent — iteratively paraphrases raw user intent + addendums into a system-aligned curated intent."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.models.advice import AnchorActivity, ConditionalRule, CuratedIntent
from vacation_planner.tools.geocoding import NominatimGeocoder
from vacation_planner.tools.nps import NPSClient

PROMPT_PATH = Path(__file__).resolve().parent.parent / "llm" / "prompts" / "intent_curator.md"


class _CuratedIntentLLMOutput(BaseModel):
    paraphrased_intent_markdown: str = Field(
        description="Clean, structured Markdown restatement of the complete user intent + all addendums aligned with planner capabilities."
    )
    conditional_rules: list[ConditionalRule] = Field(
        default_factory=list,
        description="Conditional instructions such as 'look for attraction X if passing through Y'.",
    )
    anchor_activities: list[AnchorActivity] = Field(
        default_factory=list,
        description="Specific hikes or activities requested inside an anchor park or city.",
    )
    avoid_places: list[str] = Field(
        default_factory=list,
        description="Places or attractions the user explicitly wants to avoid or skip.",
    )
    city_basecamp_hints: list[str] = Field(
        default_factory=list,
        description="Hints about staying in nearby cities/hotels to cover multiple POIs.",
    )
    ambiguities_and_questions: list[str] = Field(
        default_factory=list,
        description="2-4 concise clarifying questions or assumptions for the user to confirm before Phase 1.",
    )


class IntentCuratorAgent:
    """
    Phase 0 agent that paraphrases raw human intent (and any iterative addendums)
    into a clean CuratedIntent before Phase 1 parsing and routing.
    """

    def __init__(
        self,
        gateway: OpenRouterGateway,
        geocoder: NominatimGeocoder | None = None,
        nps_client: NPSClient | None = None,
    ) -> None:
        self.gateway = gateway
        self.geocoder = geocoder
        self.nps_client = nps_client

    def _resolve_point(self, place_name: str):
        if self.nps_client is not None:
            curated = self.nps_client.find_curated_by_name(place_name)
            if curated is not None:
                return curated.geo
        if self.geocoder is not None:
            res = self.geocoder.geocode(place_name)
            if res is not None:
                return res[0]
        return None

    def curate(
        self,
        *,
        trip_id: str,
        raw_intent_text: str,
        previous: CuratedIntent | None = None,
        addendum: str | None = None,
    ) -> CuratedIntent:
        """Curate raw intent (or re-curate with a new human addendum)."""
        addendums = list(previous.addendums) if previous else []
        if addendum and addendum.strip():
            addendums.append(addendum.strip())
        next_version = (previous.curator_version + 1) if previous else 1

        system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
        addendum_block = ""
        if addendums:
            numbered = "\n".join(f"{i + 1}. {a}" for i, a in enumerate(addendums))
            addendum_block = f"\n\nHUMAN ADDENDUMS / REVISIONS (merge and prioritize latest):\n{numbered}"

        prev_block = ""
        if previous is not None:
            prev_block = (
                f"\n\nPREVIOUS CURATED INTENT (v{previous.curator_version}):\n"
                f"{previous.paraphrased_intent_markdown}"
            )

        user_prompt = (
            f"Curate and paraphrase the user's vacation intent (Version {next_version}).\n"
            f"Return JSON matching this exact schema:\n"
            f"{json.dumps(_CuratedIntentLLMOutput.model_json_schema(), indent=2)}\n\n"
            f"ORIGINAL RAW INTENT:\n{raw_intent_text}"
            f"{prev_block}"
            f"{addendum_block}"
        )

        llm_out = self.gateway.complete_structured(
            task_name=f"phase0_curate_v{next_version}",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=_CuratedIntentLLMOutput,
            trip_id=trip_id,
            max_tokens=2200,
        )

        # Deterministically geocode conditional rules so Phase 1 can test corridor proximity
        resolved_rules: list[ConditionalRule] = []
        for rule in llm_out.conditional_rules:
            if rule.condition_geo is None:
                rule.condition_geo = self._resolve_point(rule.condition_place)
            if rule.target_geo is None:
                rule.target_geo = self._resolve_point(rule.target_attraction)
            resolved_rules.append(rule)

        return CuratedIntent(
            trip_id=trip_id,
            curator_version=next_version,
            raw_intent_text=raw_intent_text,
            addendums=addendums,
            paraphrased_intent_markdown=llm_out.paraphrased_intent_markdown,
            conditional_rules=resolved_rules,
            anchor_activities=llm_out.anchor_activities,
            avoid_places=llm_out.avoid_places,
            city_basecamp_hints=llm_out.city_basecamp_hints,
            ambiguities_and_questions=llm_out.ambiguities_and_questions,
        )
