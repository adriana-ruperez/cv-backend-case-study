import asyncio
import logging
import math
from typing import Literal

import httpx

from src.cv._matching.views import EmploymentEvidence
from src.utils.settings import env

logger = logging.getLogger(__name__)


class JevEmploymentClassifier:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport

    async def classify(self, first: EmploymentEvidence, second: EmploymentEvidence) -> Literal["same", "different", "uncertain"]:
        key = env.TYPESAFE_API_KEY
        if key is None:
            return "uncertain"
        state = {"first": self._entry(first), "second": self._entry(second)}
        questions = {
            "same_employer": self._question(
                "Do these entries identify the same employer? Require affirmative employer evidence; "
                "similar names or legal suffix removal alone are insufficient."
            ),
            "same_underlying_role": self._question(
                "Do these entries describe the same underlying role? Translations, gender variants, abbreviations, "
                "and added specialization can describe one role. A title change alone does not establish a distinct role."
            ),
            "compatible_period": self._question(
                "Could these dates describe one continuous employment period at their supplied precision? "
                "Year-only dates span possible months. Small differences in stated months require context, not automatic rejection."
            ),
            "distinct_role_or_promotion_evidence": self._question(
                "Is there affirmative evidence of distinct roles or a promotion beyond different title wording? "
                "Use role and description evidence; missing or different city or description alone is insufficient."
            ),
            "separate_period_or_rehire_evidence": self._question(
                "Is there affirmative evidence of separate employment periods or a rehire? "
                "Use the supplied date precision and context; compatible dates alone do not prove identity."
            ),
        }
        payload = {"model": env.CAREER_MATCHING_JEV_MODEL, "state": state, "questions": questions}
        try:
            async with asyncio.timeout(2):
                async with httpx.AsyncClient(transport=self.transport, timeout=2) as client:
                    response = await client.post(
                        "https://api.typesafe.ai/v1/systemone",
                        headers={"Authorization": f"Bearer {key.get_secret_value()}"},
                        json=payload,
                    )
                    response.raise_for_status()
                    body = response.json()
                    probabilities = self._probabilities(body)
        except (TimeoutError, httpx.HTTPError, ValueError, TypeError):
            logger.warning("Jev employment decision unavailable or unusable")
            return "uncertain"
        except Exception:
            logger.warning("Jev employment decision failed unexpectedly")
            return "uncertain"
        if probabilities is None:
            logger.warning("Jev employment decision returned unusable answers")
            return "uncertain"
        logger.info("Jev employment decision model: %s", body["model"])
        return self._decision(first, second, probabilities)

    def _entry(self, entry: EmploymentEvidence) -> dict[str, object]:
        return {
            "employer": entry.employer,
            "title": entry.title,
            "city": entry.city,
            "description": entry.description,
            "start": {"year": entry.start_year, "month": entry.start_month},
            "end": {"year": entry.end_year, "month": entry.end_month},
        }

    def _question(self, instructions: str) -> dict[str, str]:
        return {"type": "noul", "instructions": instructions}

    def _probabilities(self, body: object) -> dict[str, float] | None:
        if not isinstance(body, dict) or not isinstance(body.get("model"), str) or not body["model"]:
            return None
        answers = body.get("answers")
        if not isinstance(answers, dict):
            return None
        result: dict[str, float] = {}
        keys = (
            "same_employer", "same_underlying_role", "compatible_period",
            "distinct_role_or_promotion_evidence", "separate_period_or_rehire_evidence",
        )
        for name in keys:
            answer = answers.get(name)
            if not isinstance(answer, dict) or answer.get("type") != "noul":
                return None
            value = answer.get("noul")
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 <= value <= 1:
                return None
            result[name] = float(value)
        return result

    def _decision(
        self, first: EmploymentEvidence, second: EmploymentEvidence, probabilities: dict[str, float]
    ) -> Literal["same", "different", "uncertain"]:
        yes = env.CAREER_MATCHING_JEV_YES_MIN
        no = env.CAREER_MATCHING_JEV_NO_MAX
        employer = probabilities["same_employer"]
        role = probabilities["same_underlying_role"]
        period = probabilities["compatible_period"]
        distinct_role = probabilities["distinct_role_or_promotion_evidence"]
        rehire = probabilities["separate_period_or_rehire_evidence"]
        if (role >= yes and distinct_role >= yes) or (period >= yes and rehire >= yes):
            return "uncertain"
        has_employers = bool(first.employer and second.employer)
        has_titles = bool(first.title and second.title)
        has_roles = bool((first.title or first.description) and (second.title or second.description))
        has_dates = bool((first.start_year or first.end_year) and (second.start_year or second.end_year))
        if (
            has_employers and has_titles and has_dates and employer >= yes and role >= yes
            and period >= yes and distinct_role <= no and rehire <= no
        ):
            return "same"
        if has_employers and employer <= no:
            return "different"
        if has_roles and role <= no and distinct_role >= yes:
            return "different"
        if has_dates and period <= no and rehire >= yes:
            return "different"
        return "uncertain"
