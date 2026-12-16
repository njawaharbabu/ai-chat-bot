"""Dated FEMA rules engine for NRI India Desk (Screens D1-D8, A6, F1-F4).

All outputs are explicitly marked as preliminary regulatory triage only.
Human FEMA Advocate / CA sign-off is required before formal advice or certification.
"""

from datetime import datetime, timezone
from typing import List

from app.schemas import (
    ChecklistItem,
    HealthCheckRequest,
    HealthCheckResult,
    InvestmentPrecheckRequest,
    InvestmentPrecheckResult,
    RepatriationRequest,
    RepatriationResult,
)

RULE_VERSION = "2026-11-18.v1"
EFFECTIVE_DATE = "2026-04-01"
NRO_ANNUAL_REPATRIATION_LIMIT_USD = 1_000_000.0


def run_fema_health_check(req: HealthCheckRequest) -> HealthCheckResult:
    """Evaluate Screen D2 (FEMA health check) inputs and surface assumptions/gaps."""
    findings: List[str] = []
    assumptions: List[str] = [
        "FEMA residency depends on intention to reside outside India for employment, business, or an uncertain period—not departure date alone (separate from Income-Tax day counts).",
    ]
    missing_info: List[str] = []
    actions: List[str] = []

    if req.residency_indication == "uncertain_borderline":
        findings.append(
            "Residency status is borderline or uncertain; both FEMA status and Income-Tax residential status require explicit CA/Advocate confirmation before transacting."
        )
        actions.append("Confirm India day counts and overseas employment/stay intent with your CA.")
    else:
        assumptions.append(f"Preliminary residency treated as '{req.residency_indication}' pending CA confirmation.")

    if req.india_days_current_fy is None:
        missing_info.append("Number of days spent in India during the current financial year (1 Apr – 31 Mar).")
    elif req.india_days_current_fy >= 120:
        findings.append(
            f"Reported {req.india_days_current_fy} days in India this FY—borderline threshold for Income-Tax residency; keep tax and FEMA assessments separate."
        )

    if req.has_resident_savings:
        findings.append(
            "Resident savings account detected: Under FEMA, an NRI cannot continue holding a regular resident savings account and should redesignate it to an NRO account."
        )
        actions.append("Submit bank redesignation request (Resident Savings -> NRO) with passport, visa/OCI, and overseas address proof.")

    if req.has_nre_nro_fcnr:
        findings.append(
            "NRE / NRO / FCNR accounts reported: Verify KYC, nominee details, and interest-tax treatment (NRE/FCNR vs. taxable NRO)."
        )
    else:
        missing_info.append("Confirmation of whether existing Indian bank accounts are NRE, NRO, or resident accounts.")

    if req.has_india_investments:
        findings.append(
            "Indian investments reported: Mutual fund KYC (including FATCA/CRS) and PIS/Non-PIS demat mapping should match current NRI status."
        )
        actions.append("Review demat and mutual fund folio residency tags (NRE vs. NRO).")

    if req.has_india_property:
        findings.append(
            "Indian property reported: Rental income must route through NRO (with 30% + applicable surcharge/cess TDS compliance unless lower deduction applies); sale repatriation needs CA certification."
        )

    if req.has_loans_gifts_inheritance:
        findings.append(
            "Loans, gifts, or inheritance reported: Cross-border gifts and inherited assets carry distinct FEMA ceilings and documentation trails."
        )
        missing_info.append("Details of relationship, source/deed, and whether funds sit in NRO or resident account.")

    if req.recent_status_change != "none":
        findings.append(
            f"Recent status change ('{req.recent_status_change}') flagged: Account redesignation and portfolio re-tagging timelines apply immediately on status transition."
        )

    if not findings:
        findings.append("No immediate red-flag items selected, but a baseline account and status verification is still required.")
        missing_info.append("List of active Indian bank accounts, demat folios, and property ownership details.")

    actions.append("Submit findings to your assigned FEMA Advocate for formal review before acting.")

    status = "needs_attention" if (req.has_resident_savings or req.recent_status_change != "none") else "review_recommended"
    if len(missing_info) >= 3 and status != "needs_attention":
        status = "incomplete_info"

    return HealthCheckResult(
        preliminary_status=status,
        rule_version=RULE_VERSION,
        effective_date=EFFECTIVE_DATE,
        findings=findings,
        assumptions=assumptions,
        missing_info=missing_info,
        recommended_actions=actions,
        requires_advocate_review=True,
        disclaimer=(
            "Preliminary FEMA triage only—not a formal compliance certificate or legal opinion. "
            "Your assigned FEMA Advocate must review and approve before any advisory report is released."
        ),
    )


def _checklist_for_repatriation(source: str) -> List[ChecklistItem]:
    """Return source-specific evidence checklist matching Screens D5-D6."""
    if source == "nre_fcnr_principal_interest":
        return [
            ChecklistItem(name="Bank remittance instruction / A2 form", status="needed", owner="Client"),
            ChecklistItem(name="NRE / FCNR account statement", status="needed", owner="Client"),
        ]

    items = [
        ChecklistItem(name="Bank statement showing credit of funds", status="needed", owner="Client"),
        ChecklistItem(name="Tax payment proof / Form 26AS / AIS & challan", status="needed", owner="Client"),
        ChecklistItem(name="Source of funds note", status="needed", owner="Client"),
        ChecklistItem(
            name="CA certificate (Form 15CB) & Form 15CA preparation",
            status="we_prepare",
            owner="Chartered Accountant",
            note="Fee and turnaround time shown before work begins.",
        ),
        ChecklistItem(
            name="Advocate FEMA review before bank pack release",
            status="we_prepare",
            owner="FEMA Advocate",
        ),
    ]
    if source == "sale_of_property":
        items.insert(0, ChecklistItem(name="Registered sale deed & purchase deed", status="needed", owner="Client"))
    elif source == "inheritance_or_gift":
        items.insert(0, ChecklistItem(name="Will / probate / succession or registered gift deed", status="needed", owner="Client"))
    elif source == "rental_income":
        items.insert(0, ChecklistItem(name="Lease agreement & rent TDS certificate (Form 16A)", status="needed", owner="Client"))
    return items


def run_repatriation_check(req: RepatriationRequest, indicative_inr_per_usd: float = 85.0) -> RepatriationResult:
    """Evaluate Screens D4-D5 (Plan a repatriation) using dated FEMA limits."""
    fx_rate = indicative_inr_per_usd if indicative_inr_per_usd > 0 else 85.0
    amount_usd = round(req.amount_inr / fx_rate, 2)
    fx_timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    assumptions: List[str] = [
        f"Indicative FX conversion used: 1 USD = INR {fx_rate:.2f} (captured {fx_timestamp}); bank TT rate at execution will differ.",
        f"Residency treated as '{req.residency_indication}' pending CA/Advocate confirmation.",
    ]
    missing_info: List[str] = [
        "Confirmation of exact bank account type holding the funds (NRE vs. NRO).",
        "Verification of capital-gains or income-tax discharge and Form 26AS/AIS match.",
    ]
    reasons: List[str] = []

    if req.source_of_funds == "nre_fcnr_principal_interest":
        preliminary_status = "allowed"
        annual_limit = None
        remaining_limit = None
        reasons.append(
            "Balances held in NRE and FCNR(B) accounts (principal and interest) are generally freely repatriable without the USD 1 million NRO annual cap."
        )
    else:
        annual_limit = NRO_ANNUAL_REPATRIATION_LIMIT_USD
        projected_total = req.fy_already_repatriated_usd + amount_usd
        remaining_limit = round(max(0.0, annual_limit - projected_total), 2)

        if req.residency_indication in ("likely_resident", "uncertain_borderline"):
            preliminary_status = "requires_advocate_review"
            reasons.append(
                "Current residency is resident or borderline; NRO USD 1M repatriation rules vs. LRS (USD 250k) eligibility must be verified by an Advocate/CA first."
            )
        elif projected_total <= annual_limit:
            preliminary_status = "allowed_with_conditions"
            reasons.append(
                f"Projected FY total (USD {projected_total:,.2f}) is within the USD 1,000,000 per financial year FEMA limit for NRO/asset-sale repatriation, subject to tax clearance and CA certification."
            )
        else:
            preliminary_status = "requires_advocate_review"
            reasons.append(
                f"Projected FY total (USD {projected_total:,.2f}) exceeds the standard USD 1,000,000 per financial year cap; RBI approval or staged multi-FY remittance planning is required."
            )

        if req.source_of_funds == "sale_of_property":
            reasons.append(
                "For immovable property sale proceeds, repatriation is subject to tax deduction/payment, holding-period/acquisition-mode rules (foreign exchange vs. rupee funds), and the two-residential-property limit where applicable."
            )
            missing_info.append("Original acquisition source (foreign inward remittance vs. rupee funds) and number of residential properties previously repatriated.")

    return RepatriationResult(
        preliminary_status=preliminary_status,
        rule_version=RULE_VERSION,
        effective_date=EFFECTIVE_DATE,
        amount_inr=req.amount_inr,
        indicative_amount_usd=amount_usd,
        indicative_fx_rate=fx_rate,
        fx_timestamp=fx_timestamp,
        annual_limit_usd=annual_limit,
        remaining_limit_usd=remaining_limit,
        reasons=reasons,
        assumptions=assumptions,
        missing_info=missing_info,
        checklist=_checklist_for_repatriation(req.source_of_funds),
        custody_notice="NRI India Desk never holds, pools, or transfers client money. Funds move directly through your own bank.",
        disclaimer=(
            "Preliminary eligibility assessment only—not a binding approval from your AD bank or RBI. "
            "Final eligibility depends on supporting evidence, CA certification (15CA/15CB), and FEMA Advocate sign-off."
        ),
    )


def run_investment_precheck(req: InvestmentPrecheckRequest) -> InvestmentPrecheckResult:
    """Evaluate Screen D8 (Can I invest in this?) — strictly regulatory pre-check, never investment advice."""
    assumptions: List[str] = [
        f"Country of residence: {req.country_of_residence}; regulatory route depends on FEMA NRI/OCI status.",
    ]
    missing_info: List[str] = []
    notes: List[str] = []

    if req.funding_route == "unknown":
        missing_info.append("Whether investment will be funded via NRE (repatriable) or NRO (non-repatriable) account.")

    if req.asset_category == "agricultural_plantation_farmhouse":
        route = "Restricted — generally not permitted for NRIs/OCIs without specific RBI approval"
        signal = "restricted_or_requires_rbi_approval"
        notes.append(
            "Under FEMA Non-Debt Instruments Rules, NRIs/OCIs generally cannot purchase agricultural land, plantation property, or farmhouses in India (inheritance/prior acquisition cases require specialist title & FEMA review)."
        )
    elif req.asset_category == "listed_shares_mutual_funds":
        route = "Repatriable (NRE + PIS / Non-PIS) or Non-Repatriable (NRO)"
        signal = "eligible_with_conditions"
        notes.append(
            "Listed equity shares on a repatriable basis generally require a Portfolio Investment Scheme (PIS) / designated AD bank route; mutual funds do not require PIS but require updated NRI KYC."
        )
        if any(c in req.country_of_residence.lower() for c in ("united states", "usa", "us", "canada")):
            notes.append(
                "US/Canada residents face FATCA/PFIC and AMC acceptance restrictions on many Indian mutual funds; verify AMC eligibility before investing."
            )
    elif req.asset_category == "reit_invit_unlisted":
        route = "Repatriable or Non-Repatriable subject to sectoral caps & pricing guidelines"
        signal = "requires_review"
        notes.append(
            "Unlisted shares, REITs, and InvITs carry specific FEMA pricing, sectoral cap, and FC-TRS / FC-GPR reporting rules when transacted by an NRI."
        )
        missing_info.append("Target instrument type, sector, and whether transfer is from a resident or non-resident.")
    else:  # llp_property_gift_city
        route = "Conditional route (GIFT City IFSC / LLP / residential-commercial property)"
        signal = "eligible_with_conditions"
        notes.append(
            "Residential/commercial property (non-agricultural) and eligible GIFT City (IFSC) products are permitted under specific FEMA/IFSCA routes; LLPs are permitted only in sectors allowing 100% FDI without performance-linked conditions."
        )
        missing_info.append("Specific asset type (residential/commercial property vs. LLP vs. GIFT City IFSC product).")

    return InvestmentPrecheckResult(
        preliminary_route=route,
        eligibility_signal=signal,
        rule_version=RULE_VERSION,
        effective_date=EFFECTIVE_DATE,
        regulatory_notes=notes,
        assumptions=assumptions,
        missing_info=missing_info,
        disclaimer=(
            "Regulatory pre-check only—not investment advice. We do not recommend specific securities or products; "
            "product recommendations require an appropriately authorised adviser/partner."
        ),
    )
