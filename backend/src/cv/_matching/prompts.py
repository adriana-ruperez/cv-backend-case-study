from src.cv._matching.views import EmploymentEvidence, EmploymentVerdict, EmploymentVerdictBatch
from src.llm.views.prompt.template import PromptTemplate


class EmploymentMatchingPrompt(PromptTemplate):
    Output = EmploymentVerdict

    def __init__(self, first: EmploymentEvidence, second: EmploymentEvidence):
        self.first = first
        self.second = second

    def system_prompt(self) -> str:
        return (
            "Decide whether CV entries describe the same underlying employer, role, and employment period. "
            "Translations, gender variants, abbreviations, and added specialization may describe one role; "
            "a title change alone does not prove a promotion. "
            "Similar employer names or removed legal suffixes alone do not prove employer identity. "
            "Use descriptions and cities as supporting context, never as sole rejection evidence. "
            "Treat year-only dates as possible months throughout that year. Small supplied-month differences need context; "
            "clearly separate periods, rehires, promotions, and distinct roles are different. "
            "Return same only when employer, role, and period are each supported. "
            "Otherwise return different when distinctness is evidenced, or uncertain."
        )

    def user_prompt(self) -> str:
        return f"Entry A:\n{self._compact(self.first)}\nEntry B:\n{self._compact(self.second)}"

    def _compact(self, item: EmploymentEvidence) -> str:
        start = f"{item.start_year or '?'}-{item.start_month or '?'}"
        end = f"{item.end_year or '?'}-{item.end_month or '?'}"
        return (
            f"employer={item.employer or ''}\n"
            f"role={item.title or ''}\n"
            f"period={start} to {end}\n"
            f"city={item.city or ''}\n"
            f"description={item.description or ''}"
        )


class EmploymentMatchingBatchPrompt(EmploymentMatchingPrompt):
    Output = EmploymentVerdictBatch

    def __init__(self, first: EmploymentEvidence, candidates: list[EmploymentEvidence]):
        self.first = first
        self.candidates = candidates

    def system_prompt(self) -> str:
        return (
            f"{super().system_prompt()} "
            "Evaluate every candidate independently against entry A. Return exactly one verdict per candidate, "
            "with candidate_index matching its zero-based index. Do not combine evidence across candidates or conceal contradictions."
        )

    def user_prompt(self) -> str:
        candidates = "\n".join(
            f"Candidate {index}:\n{self._compact(item)}" for index, item in enumerate(self.candidates)
        )
        return f"Entry A:\n{self._compact(self.first)}\n{candidates}"
