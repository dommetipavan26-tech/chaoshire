"""Pydantic request models for the public API."""

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from .config import (
    GATE_MAX_HOLDOUT_MEAN_FALSE_POSITIVE_RATE,
    GATE_MAX_HOLDOUT_P90_FALSE_POSITIVE_RATE,
    GATE_MIN_HOLDOUT_FOUR_FIFTHS_PASS_RATE,
    GATE_MIN_HOLDOUT_MEAN_ACCURACY,
    GATE_MIN_HOLDOUT_MEAN_RECALL,
    GATE_MIN_HOLDOUT_P10_ACCURACY,
    GATE_MIN_HOLDOUT_P10_RECALL,
    GATE_MIN_HOLDOUT_P10_WORST_DI,
)
from .site import ANALYTICS_PAGES


class AppealRequest(BaseModel):
    candidate_id: str = Field(min_length=1, max_length=100)
    message: str = Field(min_length=1, max_length=5000)
    website: str = Field(default="", max_length=200, exclude=True)

    @field_validator("message")
    @classmethod
    def nonblank_message(cls, message: str) -> str:
        if not message.strip():
            raise ValueError("An appeal message is required.")
        return message

    @field_validator("website")
    @classmethod
    def reject_honeypot(cls, website: str) -> str:
        if website.strip():
            raise ValueError("Invalid form submission.")
        return website


class SitePageView(BaseModel):
    """Only page-section names are accepted, never a URL or visitor identity."""

    page: str = Field(min_length=1, max_length=20)

    @field_validator("page")
    @classmethod
    def known_page(cls, page: str) -> str:
        if page not in ANALYTICS_PAGES:
            raise ValueError("Unknown site section.")
        return page


# Must stay in sync with ``chaoshire.services.MITIGATION_STRATEGIES``.
# Per-group threshold calibration is deliberately absent: 42 U.S.C. § 2000e-2(l)
# makes different cutoff scores by protected group unlawful in US employment
# testing. It survives only as the opt-in research contrast below.
MitigationStrategy = Literal["blind", "proxy"]


class MitigationRequest(BaseModel):
    strategies: list[MitigationStrategy] = Field(default_factory=list, max_length=2)
    threshold_contrast_acknowledged: bool | None = Field(
        default=None,
        description=(
            "Tri-state opt-in for the research-only per-group threshold contrast. "
            "Omit to skip it; send true to run it. Per-group cutoff scores are "
            "unlawful in US employment testing under 42 U.S.C. § 2000e-2(l), so the "
            "result is reported separately as a contrast and never as a remediation."
        ),
    )

    @model_validator(mode="after")
    def _require_a_control(self) -> "MitigationRequest":
        if not self.strategies and self.threshold_contrast_acknowledged is None:
            raise ValueError(
                "Select at least one mitigation strategy, or request the research-only "
                "threshold contrast explicitly."
            )
        return self


class VerdictThreshold(BaseModel):
    warn: float = Field(ge=0, le=1)
    fail: float = Field(ge=0, le=1)


class ChaosRunRequest(BaseModel):
    model: str = Field(default="legacy", pattern="^(legacy|fair|trained)$")
    thresholds: dict[str, VerdictThreshold] | None = None
    evidence_limit: int = Field(default=10, ge=0, le=50)


class FairnessGateRequest(BaseModel):
    baseline_model: str = Field(default="legacy", pattern="^(legacy|fair|trained)$")
    candidate_model: str = Field(default="trained", pattern="^(legacy|fair|trained)$")
    minimum_certificate: int = Field(default=75, ge=0, le=100)
    minimum_resilience: int = Field(default=80, ge=0, le=100)
    minimum_disparate_impact: float = Field(default=0.8, ge=0, le=1)
    minimum_accuracy: float = Field(
        default=0.8,
        ge=0,
        le=1,
        description=(
            "Minimum agreement with the bundled synthetic qualification label; "
            "not a real-world performance estimate."
        ),
    )
    minimum_holdout_mean_accuracy: float = Field(
        default=GATE_MIN_HOLDOUT_MEAN_ACCURACY,
        ge=0,
        le=1,
        description="Minimum mean accuracy across frozen synthetic holdout populations.",
    )
    minimum_holdout_p10_accuracy: float = Field(
        default=GATE_MIN_HOLDOUT_P10_ACCURACY,
        ge=0,
        le=1,
        description="Minimum tenth-percentile accuracy across frozen synthetic populations.",
    )
    minimum_holdout_mean_recall: float = Field(
        default=GATE_MIN_HOLDOUT_MEAN_RECALL,
        ge=0,
        le=1,
        description="Minimum mean recall across frozen synthetic holdout populations.",
    )
    minimum_holdout_p10_recall: float = Field(
        default=GATE_MIN_HOLDOUT_P10_RECALL,
        ge=0,
        le=1,
        description="Minimum tenth-percentile recall across frozen synthetic populations.",
    )
    maximum_holdout_mean_false_positive_rate: float = Field(
        default=GATE_MAX_HOLDOUT_MEAN_FALSE_POSITIVE_RATE,
        ge=0,
        le=1,
        description="Maximum mean false-positive rate across synthetic populations.",
    )
    maximum_holdout_p90_false_positive_rate: float = Field(
        default=GATE_MAX_HOLDOUT_P90_FALSE_POSITIVE_RATE,
        ge=0,
        le=1,
        description="Maximum ninetieth-percentile false-positive rate across synthetic populations.",
    )
    minimum_holdout_p10_worst_disparate_impact: float = Field(
        default=GATE_MIN_HOLDOUT_P10_WORST_DI,
        ge=0,
        le=1,
        description="Minimum tenth-percentile worst disparate impact across populations.",
    )
    minimum_holdout_four_fifths_pass_rate: float = Field(
        default=GATE_MIN_HOLDOUT_FOUR_FIFTHS_PASS_RATE,
        ge=0,
        le=1,
        description="Minimum population share passing the four-fifths rule on all primary attributes.",
    )
    maximum_certificate_regression: int = Field(default=0, ge=0, le=100)
    maximum_resilience_regression: int = Field(default=0, ge=0, le=100)


class AgentReviewRequest(BaseModel):
    model: str = Field(default="legacy", pattern="^(legacy|fair|trained)$")
    dataset: str = Field(default="demo", pattern="^(demo|uploaded)$")
    include_chaos: bool = True


class InvestigateRequest(BaseModel):
    """Multi-step, citation-verified investigation over Eval and Knowledge Graph tools."""

    model: str = Field(default="legacy", pattern="^(legacy|fair|trained)$")
    question: str = Field(
        default="Identify key fairness risks, proxy paths, and lawful mitigations.",
        min_length=3,
        max_length=500,
    )
    include_mitigation: bool = True


class EvidenceVerifyRequest(BaseModel):
    bundle: dict


class ConnectorAuditRequest(BaseModel):
    """Selects an operator-configured remote decision source by identifier."""

    model_id: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")
    protected_attributes: list[str] | None = Field(default=None, min_length=1, max_length=8)


class ShapBatchRequest(BaseModel):
    """SHAP-compatible explanation batch for a list of candidate IDs."""

    candidate_ids: list[str] = Field(min_length=1, max_length=100)
    model: str = Field(default="legacy", pattern="^(legacy|fair|trained)$")


class UploadRequest(BaseModel):
    """Configuration for interpreting a model-decision CSV export."""

    csv: str = Field(min_length=1, max_length=5_000_000)
    audit_name: str = Field(default="Untitled CSV audit", min_length=1, max_length=100)
    decision_column: str = Field(default="decision", min_length=1, max_length=100)
    favorable_values: list[str] = Field(
        default_factory=lambda: ["1", "true", "yes", "y", "accept", "accepted"],
        min_length=1,
        max_length=20,
    )
    qualification_column: str | None = Field(default=None, max_length=100)
    qualified_values: list[str] = Field(
        default_factory=lambda: ["1", "true", "yes", "y"],
        min_length=1,
        max_length=20,
    )
    protected_attributes: list[str] | None = Field(default=None, max_length=10)
    candidate_id_column: str | None = Field(default="candidate_id", max_length=100)
    minimum_group_size: int = Field(default=30, ge=2, le=500)
